"""Daily canary: run the real parsers against the live Blizzard site.

The test suite parses captured fixtures in tests/fixtures/, so it stays green
when Blizzard changes its markup or ships content this repo does not know
about. Nothing else notices until a user reports wrong data — the worker's old
check_new_hero task could only send a Discord message, and it runs on the VPS
with no access to this repository.

This closes that gap using the project's own parsers, so there is no second
copy of the scraping logic to keep in sync. It deliberately does *not* run on
pull requests: Blizzard being slow or down must never block a merge.

One check points the other way — at our own live API — for the same reason: the
daily hero-stats snapshot job can stop recording without anything noticing.

Exits non-zero when it finds drift, which turns the scheduled workflow red.

Run locally with:
    PYTHONPATH=. POSTGRES_PASSWORD=x uv run python scripts/check_blizzard_drift.py
"""

from __future__ import annotations

import csv
import io
import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx2

from app.config import settings
from app.domain.enums import CompetitiveDivisionFilter, HeroGamemode, HeroKey, Role
from app.domain.parsers.hero import parse_hero_html
from app.domain.parsers.heroes import parse_heroes_html
from app.domain.parsers.roles import parse_roles_html
from app.domain.utils.csv_reader import read_csv_file

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from app.domain.models.hero import HeroListEntry


LOCALE = "en-us"
TIMEOUT = 30

# --fix writes the mechanical part of a new hero into heroes.csv instead of only
# reporting it. Used by the scheduled workflow, which opens a PR with the result.
FIX = "--fix" in sys.argv

failures: list[str] = []
warnings: list[str] = []


def fail(message: str) -> None:
    print(f"  FAIL: {message}")
    failures.append(message)


def warn(message: str) -> None:
    print(f"  WARN: {message}")
    warnings.append(message)


def fetch(path: str) -> str:
    """Fetch a Blizzard page, mirroring what the app's client asks for."""
    url = f"{settings.blizzard_host}/{LOCALE}{path}"
    response = httpx2.get(
        url,
        headers={"Accept": "text/html"},
        timeout=TIMEOUT,
        follow_redirects=True,
    )
    response.raise_for_status()
    return response.text


def _rewrite_heroes_csv(edit: Callable[[list[dict[str, str]]], None]) -> None:
    """Apply *edit* to heroes.csv's rows in place and write the file back."""
    path = (
        Path(__file__).parent.parent
        / "app"
        / "domain"
        / "utils"
        / "data"
        / "heroes.csv"
    )
    with path.open(encoding="utf-8", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        fieldnames = reader.fieldnames or []
        rows = list(reader)

    edit(rows)

    with path.open("w", encoding="utf-8", newline="") as csv_file:
        # csv defaults to CRLF, which rewrites every line of a LF file and buries
        # a one-hero change in a whole-file diff.
        writer = csv.DictWriter(csv_file, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

    # The cached reader would otherwise hand back the pre-write rows.
    read_csv_file.cache_clear()


def add_heroes_to_csv(new_heroes: Sequence[Mapping[str, Any]]) -> None:
    """Insert new heroes into heroes.csv, alphabetically, with zeroed hitpoints.

    Only key/name/role can be filled from the Blizzard page. Hitpoints appear
    nowhere on the site, so they land as 0 and the check above keeps failing
    until someone supplies them — the point is to remove the mechanical part of
    the edit, not to pretend the data is complete.

    Existing rows are left exactly as they are; the file is only nearly sorted
    and reordering it would bury the real change in noise.
    """

    def insert(rows: list[dict[str, str]]) -> None:
        for hero in sorted(new_heroes, key=lambda h: h["key"]):
            row = {
                "key": hero["key"],
                "name": hero["name"],
                "role": hero["role"],
                "health": "0",
                "armor": "0",
                "shields": "0",
                "health_6v6": "0",
                "armor_6v6": "0",
                "shields_6v6": "0",
            }
            position = next(
                (i for i, existing in enumerate(rows) if existing["key"] > hero["key"]),
                len(rows),
            )
            rows.insert(position, row)
            print(f"  added {hero['key']!r} to heroes.csv (hitpoints left at 0)")

    _rewrite_heroes_csv(insert)


def set_hero_roles(roles: Mapping[str, str]) -> None:
    """Overwrite the role column for the given hero keys, touching nothing else."""

    def update(rows: list[dict[str, str]]) -> None:
        for row in rows:
            if row["key"] in roles:
                print(f"  {row['key']!r}: role {row['role']} -> {roles[row['key']]}")
                row["role"] = roles[row["key"]]

    _rewrite_heroes_csv(update)


def check_heroes() -> list[HeroListEntry]:
    """Parse the live heroes index and compare its keys with the HeroKey enum."""
    print("=== heroes index ===")
    heroes = parse_heroes_html(fetch(settings.heroes_path))

    if not heroes:
        fail("the heroes page parsed to an empty list — markup likely changed")
        return []
    print(f"  parsed {len(heroes)} heroes")

    live_keys = {hero["key"] for hero in heroes}
    known_keys = {key.value for key in HeroKey}

    # Blizzard has heroes we don't: our data is incomplete and /heroes is wrong.
    if missing := sorted(live_keys - known_keys):
        fail(
            f"new hero(es) on Blizzard missing from heroes.csv: {', '.join(missing)}. "
            "Add key/name/role; health/armor/shields are not published by Blizzard "
            "and must be filled in by hand."
        )
        if FIX:
            add_heroes_to_csv([h for h in heroes if h["key"] in set(missing)])

    # An auto-added row carries zeroed hitpoints, which no real hero has. Fail
    # until a human fills them in, so an unfinished row cannot sit in main
    # quietly serving wrong data.
    if unfilled := sorted(
        row["key"]
        for row in read_csv_file("heroes")
        if 0 in (int(row["health"] or 0), int(row["health_6v6"] or 0))
    ):
        fail(
            f"hero(es) in heroes.csv with health=0: {', '.join(unfilled)}. "
            "These rows were added automatically — fill in health/armor/shields "
            "and their _6v6 columns from the wiki infobox."
        )

    # We have heroes Blizzard doesn't. Legitimate for an unreleased hero added
    # ahead of time, so report without failing.
    if extra := sorted(known_keys - live_keys):
        warn(f"in heroes.csv but not on the live page: {', '.join(extra)}")

    for field in ("key", "name", "portrait", "role"):
        if any(not hero.get(field) for hero in heroes):
            fail(f"some heroes parsed with an empty {field!r}")

    invalid_roles = {h["role"] for h in heroes} - {r.value for r in Role}
    if invalid_roles:
        fail(f"unknown role(s) on the heroes page: {sorted(invalid_roles)}")

    known_gamemodes = {g.value for g in HeroGamemode}
    live_gamemodes = {gm for hero in heroes for gm in hero.get("gamemodes") or []}
    if unknown := sorted(live_gamemodes - known_gamemodes):
        fail(f"unknown gamemode(s) on the heroes page: {', '.join(unknown)}")

    return heroes


def check_hero_roles(heroes: Sequence[Mapping[str, Any]]) -> None:
    """Compare each live hero's role with the one heroes.csv holds."""
    # The live page is the source of truth for roles, but player career stats
    # are bucketed by the CSV's role (get_hero_role). A role swap — Sombra moves
    # from damage to support in Season 5 — would otherwise go on counting that
    # hero's playtime under the old role with nothing noticing.
    csv_roles = {row["key"]: row["role"] for row in read_csv_file("heroes")}
    if moved := {
        hero["key"]: hero["role"]
        for hero in heroes
        if hero["key"] in csv_roles and csv_roles[hero["key"]] != hero["role"]
    }:
        fail(
            "hero role(s) changed on Blizzard: "
            + ", ".join(
                f"{key} {csv_roles[key]} -> {role}"
                for key, role in sorted(moved.items())
            )
            + ". Moving to or from tank also changes health by the 150 role passive."
        )
        if FIX:
            set_hero_roles(moved)


# Upstream usually adds a hero days before Blizzard publishes its page — Doctrine
# landed there during its trial weekend while /heroes/doctrine/ still 404'd — so
# the check above alone learns about a release on launch day at the earliest.
UPSTREAM_HEROES_URL = (
    "https://raw.githubusercontent.com/TeKrop/overfast-api/main/"
    "app/domain/utils/data/heroes.csv"
)


def check_upstream_heroes() -> None:
    """Report heroes upstream carries that heroes.csv does not.

    Only key/name/role are taken. Upstream's hitpoints are not a source this
    fork trusts — its D.Mon row still held D.Va's copy-pasted numbers after ours
    was fixed — so --fix zeroes them exactly like a Blizzard-detected hero.
    """
    print("=== upstream heroes.csv ===")
    try:
        response = httpx2.get(UPSTREAM_HEROES_URL, timeout=TIMEOUT)
        response.raise_for_status()
    except httpx2.HTTPError as exc:
        # GitHub being down says nothing about Blizzard drift.
        warn(f"could not read upstream heroes.csv: {exc}")
        return

    # Read the CSV rather than HeroKey: the enum is built at import, so it would
    # not see a hero check_heroes() --fix just wrote, and we would add it twice.
    known = {row["key"] for row in read_csv_file("heroes")}
    upstream = list(csv.DictReader(io.StringIO(response.text)))
    if missing := [row for row in upstream if row["key"] not in known]:
        fail(
            "hero(es) in upstream heroes.csv missing here: "
            f"{', '.join(row['key'] for row in missing)}"
        )
        if FIX:
            add_heroes_to_csv(missing)
    else:
        print(f"  checked {len(upstream)} upstream heroes")


def check_hero_detail(hero_key: str) -> None:
    """Parse one hero page — the richest parser, and the most fragile."""
    print(f"=== hero detail ({hero_key}) ===")
    hero = parse_hero_html(fetch(f"{settings.heroes_path}{hero_key}/"))

    for field in ("name", "description", "role", "abilities"):
        if not hero.get(field):
            fail(f"hero {hero_key!r} parsed with an empty {field!r}")

    if abilities := hero.get("abilities"):
        print(f"  parsed {len(abilities)} abilities")
        if any(not a.get("name") or not a.get("description") for a in abilities):
            fail(f"hero {hero_key!r} has abilities missing a name or description")


# ── Hitpoints ────────────────────────────────────────────────────────────────
#
# Hitpoints appear nowhere on overwatch.blizzard.com — grep a hero page for
# health/armor/shield markup and there is nothing — so heroes.csv is
# hand-maintained and rots silently after balance patches. Two rows were stale
# for months before anyone noticed.
#
# But while the *values* are unpublished, the *changes* are: patch notes carry
# them as explicit deltas in a stable phrasing, e.g.
#
#     "Health reduced from 300 to 275."
#     "Shield health reduced from 275 to 250."
#
# which is enough. The "from" value is exactly what a stale row still says.

# Same page the /patch-notes endpoint parses; one constant, so a Blizzard move
# cannot leave the canary checking a URL the API no longer uses.
PATCH_NOTES_PATH = settings.patch_notes_path
PATCH_NOTE_MONTHS = 3

# Only these three map onto columns we store. Anything else in the notes —
# barrier health, a summoned turret, an ability's temporary shields — is a
# different number and must not be matched.
_HITPOINT_FIELDS = {
    "health": "health",
    "armor": "armor",
    "armor health": "armor",
    "shields": "shields",
    "shield health": "shields",
}
_DELTA_PATTERN = re.compile(
    r"\b(?P<field>Shield health|Armor health|Health|Armor|Shields)\s+"
    r"(?:was\s+)?(?:reduced|increased|lowered|raised)\s+from\s+"
    r"(?P<before>\d+)\s+to\s+(?P<after>\d+)\b"
    # Blizzard tags per-mode values "(5v5)" or "(6v6)", before or after the
    # period. Untagged means 5v5. Ignoring the tag once compared D.Mon's 6v6
    # armor 300 -> 250 against the 5v5 column and failed the run.
    r"(?:[.\s]*\((?P<mode>[56]v6)\))?",
    re.IGNORECASE,
)


def _fetch_patch_notes(months: int) -> str:
    """Return the raw HTML of the last *months* patch-note pages."""
    now = datetime.now(UTC)
    pages = []
    for offset in range(months):
        year, month = divmod((now.year * 12 + now.month - 1) - offset, 12)
        path = f"{PATCH_NOTES_PATH}/{year}/{month + 1:02d}/"
        try:
            pages.append(fetch(path))
        except httpx2.HTTPError:
            # A month with no notes 404s; that is not drift.
            continue
    return "\n".join(pages)


# Blizzard wraps each hero's changes in its own heading. Attributing a delta to
# the nearest hero name in the flattened prose looked cheaper, but the prose
# names other heroes — D.Mon's section opens "to match D.Va's" — and that blamed
# D.Va for D.Mon's armor change for a full day of red runs.
_HERO_HEADING = re.compile(
    r'<h\d[^>]*class="[^"]*PatchNotesHeroUpdate-name[^"]*"[^>]*>([^<]+)</h\d>'
)

# Tanks get +150 health from the role passive; heroes.csv stores the total while
# the patch notes publish the base. Without this every tank health change lands
# as a warning rather than a failure — silent rot in the column the guard exists
# to protect. Armor and shields take no passive.
_TANK_ROLE_PASSIVE = 150


# Since December 8, 2026 a patch can split hero changes into "5v5 Hero Updates"
# and "6v6 Hero Updates" sections, and the values inside the 6v6 one carry no
# per-line "(6v6)" tag. Reading them as 5v5 failed 45 heroes at once. The
# section applies until the next section title that is not a role, or the next
# patch title.
_SECTION_OR_PATCH_TITLE = re.compile(
    r'<h\d[^>]*class="[^"]*PatchNotes-(?:sectionTitle|patchTitle)[^"]*"[^>]*>([^<]*)</h\d>'
)


def _mode_at(html: str, position: int) -> str | None:
    """Return "6v6" or "5v5" if the title governing *position* names one."""
    # The role titles (Tank, Damage, Support) sit flat under the mode title, as
    # siblings rather than children, so they must not end its scope.
    titles = [
        m
        for m in _SECTION_OR_PATCH_TITLE.finditer(html)
        if m.start() < position
        and m[1].strip().lower() not in {"tank", "damage", "support"}
    ]
    if not titles:
        return None
    mode = re.search(r"\b(5v5|6v6)\b", titles[-1][1], re.IGNORECASE)
    return mode[1].lower() if mode else None


def hero_sections(html: str) -> list[tuple[str, str, str | None]]:
    """Split patch-note HTML into (hero, flattened body, section mode) triples."""
    headings = list(_HERO_HEADING.finditer(html))
    ends = [h.start() for h in headings[1:]] + [len(html)]
    return [
        (
            heading[1].strip(),
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html[heading.end() : end])),
            _mode_at(html, heading.start()),
        )
        for heading, end in zip(headings, ends, strict=True)
    ]


def hitpoint_findings(
    sections: list[tuple[str, str]] | list[tuple[str, str, str | None]],
    rows: dict[str, dict[str, str]],
) -> list[tuple[str, str]]:
    """Classify every published hitpoint delta against heroes.csv.

    Takes the ``(hero, body)`` pairs of Blizzard's own per-hero headings: the
    heading is the subject of everything under it, and nothing else is.

    Returns ``(level, message)`` pairs so this stays pure and testable; the
    caller dispatches them to fail()/warn().

    Only the newest note per hero and column counts. Blizzard lists the newest
    month first and, within a month, the newest patch first, so that is the
    first one met here. Judging every note on its own flagged Mauga's armor:
    September 8 took it "from 150 to 125", November 3 put it back "from 125 to
    150", and our correct 150 matched the older note's "before".
    """
    findings: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    # Blizzard typos its own headings ("wrecking Ball"), so match loosely.
    by_heading = {name.lower(): name for name in rows}

    # Self-calibrating plausibility bound. "Health reduced from 1500 to 1100" is
    # Reinhardt's barrier, not Reinhardt; "from 25 to 15" is some ability's
    # temporary shields. Neither is a number we store, so they are noise.
    # Deriving the range from our own columns avoids magic numbers, and it
    # cannot weaken detection: a mismatch requires our value to equal the
    # "from" value, which is in range by construction.
    plausible = {
        column + suffix: {
            int(row[column + suffix])
            for row in rows.values()
            if row.get(column + suffix) and int(row[column + suffix]) > 0
        }
        for column in ("health", "armor", "shields")
        for suffix in ("", "_6v6")
    }

    # A section without a mode (older pages, hand-built tests) means 5v5.
    for heading, body, *section_mode in sections:
        hero = by_heading.get(heading.lower())
        if hero is None:
            # A hero we do not carry yet; the heroes index check reports that.
            continue
        row = rows[hero]

        for match in _DELTA_PATTERN.finditer(body):
            mode = match["mode"] or (section_mode[0] if section_mode else None)
            six = (mode or "").lower() == "6v6"
            column = _HITPOINT_FIELDS[match["field"].lower()] + ("_6v6" if six else "")
            # 6v6 drops the passive's health bonus, so its column holds the base.
            passive = (
                _TANK_ROLE_PASSIVE
                if column == "health" and row.get("role") == "tank"
                else 0
            )
            before = str(int(match["before"]) + passive)
            after = str(int(match["after"]) + passive)
            note = f"patch note: {column} from {match['before']} to {match['after']}"
            if passive:
                note += f", +{passive} tank passive"

            known = plausible[column]
            if known and not (min(known) <= int(before) <= max(known)):
                continue

            # An older note for a column a newer note already covered is history.
            if (hero, column) in seen:
                continue
            seen.add((hero, column))

            ours = row[column]
            if ours == after:
                continue
            if ours == before:
                # Unambiguous: we still hold the pre-patch value.
                findings.append(
                    (
                        "fail",
                        (
                            f"{hero} {column} is {ours}, but Blizzard changed it "
                            f"to {after} ({note})"
                        ),
                    )
                )
            else:
                # Either the delta belongs to something else in the hero's
                # section — an ability, a barrier — or the value was wrong before
                # the patch too. Worth a look, not a red run.
                findings.append(
                    (
                        "warn",
                        (
                            f"{hero} {column} is {ours}; {note}. Check whether "
                            f"the note refers to this hero's own hitpoints."
                        ),
                    )
                )

    return findings


def check_hitpoints_against_patch_notes() -> None:
    """Compare heroes.csv hitpoints against the deltas Blizzard published."""
    print("=== hitpoints vs patch notes ===")

    rows = {row["name"]: row for row in read_csv_file("heroes")}
    html = _fetch_patch_notes(PATCH_NOTE_MONTHS)
    if not html.strip():
        warn("no patch notes could be fetched — hitpoints not verified")
        return

    sections = hero_sections(html)
    if not sections:
        # The heading class is the whole attribution; if Blizzard renames it,
        # every hero goes unchecked and this must say so rather than pass.
        warn("no hero sections found in the patch notes — hitpoints not verified")
        return

    findings = hitpoint_findings(sections, rows)
    for level, message in findings:
        (fail if level == "fail" else warn)(message)

    changes = sum(len(_DELTA_PATTERN.findall(body)) for _, body, _ in sections)
    print(
        f"  checked {changes} published change(s) across {len(sections)} hero section(s)"
    )


# ── Maps ─────────────────────────────────────────────────────────────────────
#
# Blizzard publishes no map list: /en-us/maps/ is an 8KB shell with zero map
# names, /en-us/maps/data/ 404s, and the rates JSON only echoes the map you
# asked for. Patch notes announce new maps, but in twelve different phrasings
# across three years — and four maps (Arena Victoriae, Gogadoro, Place Lacroix,
# Redwood Dam) were never named in any patch note at all, so a regex over them
# would miss a third of releases while inventing false positives from lines like
# "New Holiday decorations have been added to the following maps".
#
# The one structured source is the map dropdown on the hero-rates page, which is
# server-rendered *only when query parameters are present* — the bare URL serves
# the shell. Its option values are byte-identical to our key column and the
# enclosing optgroup gives the gamemode.
#
# It covers the live rotation only (31 of our 60): no arcade, retired, workshop
# or Stadium-exclusive maps. That is a real limit, not an oversight — those have
# no Blizzard-published source and stay manual.

RATES_PATH = "/rates/?input=PC&map=all-maps&role=All&region=europe&tier=All"
_MAP_SELECT = re.compile(r'<select[^>]*id="filter-map-select".*?</select>', re.DOTALL)
_OPTGROUP = re.compile(
    r'<optgroup[^>]*label="([^"]+)"(.*?)(?=<optgroup|</select>)', re.DOTALL
)
_OPTION = re.compile(r'<option[^>]*data-title="([^"]*)"[^>]*value="([a-z0-9-]+)"')


def _normalise(name: str) -> str:
    """Blizzard writes King's Row with an ASCII apostrophe, we use a typographic
    one. That is a typography choice, not drift."""
    return name.replace("\u2019", "'").casefold().strip()


def parse_rotation_maps(html: str) -> dict[str, tuple[str, str]]:
    """Return ``{key: (name, gamemode)}`` from the rates page map dropdown."""
    select = _MAP_SELECT.search(html)
    if not select:
        return {}

    maps = {}
    for group in _OPTGROUP.finditer(select.group(0)):
        gamemode = group.group(1).strip().casefold().replace(" ", "-")
        for option in _OPTION.finditer(group.group(2)):
            maps[option.group(2)] = (option.group(1), gamemode)
    return maps


def check_maps_in_rotation(html: str) -> None:
    """Every map Blizzard currently rotates must exist in maps.csv."""
    print("=== maps in live rotation ===")

    live = parse_rotation_maps(html)
    if not live:
        warn("could not read the map dropdown — the rates page layout may have changed")
        return

    ours = {row["key"]: row for row in read_csv_file("maps")}

    for key, (name, gamemode) in sorted(live.items()):
        row = ours.get(key)
        if row is None:
            fail(
                f"map {key!r} ({name}, {gamemode}) is in rotation but missing from maps.csv"
            )
            continue
        if gamemode not in row["gamemodes"].split(","):
            fail(
                f"map {key!r} is {gamemode} on Blizzard but "
                f"{row['gamemodes']!r} in maps.csv"
            )
        elif "standard" not in row["uses"].split(","):
            fail(f"map {key!r} is in rotation but its uses are {row['uses']!r}")
        elif _normalise(name) != _normalise(row["name"]):
            warn(f"map {key!r} is named {name!r} on Blizzard, {row['name']!r} here")

    print(f"  checked {len(live)} maps in rotation against {len(ours)} known")


# ── Competitive divisions ────────────────────────────────────────────────────
#
# get_division_from_icon does a bare ``CompetitiveDivision(division_name)``, so
# a rank Blizzard adds and this repo does not know raises ValueError on every
# profile that holds it. That is the one piece of Blizzard content where being
# a day late is an outage rather than a gap, and until now nothing watched it.
#
# The tier dropdown on the rates page is the same server-rendered page the map
# check already reads, so this costs no extra request.
#
# Read ``value`` (title-cased, "Grandmaster"), not ``data-title``. data-title
# looks like the machine key on most options but the last one carries
# "grandmaster_and_champion" — a label for the enum's own note that grandmaster
# includes champion, not a division. Parsing it reported a new Blizzard rank
# that does not exist.
#
# Compared against CompetitiveDivisionFilter, not CompetitiveDivision: the rates
# page has no ULTIMATE, which is deliberate upstream (see enums.py) and would
# otherwise warn every single day.

_TIER_SELECT = re.compile(r'<select[^>]*id="filter-tier-select".*?</select>', re.DOTALL)
_TIER_OPTION = re.compile(r'<option[^>]*value="([A-Za-z]+)"')

# The "All Tiers" entry is a sentinel, not a division.
_TIER_SENTINEL = "all"


def parse_rotation_tiers(html: str) -> set[str]:
    """Return the competitive divisions offered by the rates page tier dropdown."""
    select = _TIER_SELECT.search(html)
    if not select:
        return set()
    return {
        value.casefold()
        for value in _TIER_OPTION.findall(select.group(0))
        if value.casefold() != _TIER_SENTINEL
    }


def check_competitive_divisions(html: str) -> None:
    """Every division Blizzard ranks players into must exist in our enum."""
    print("=== competitive divisions ===")

    live = parse_rotation_tiers(html)
    if not live:
        warn(
            "could not read the tier dropdown — the rates page layout may have changed"
        )
        return

    ours = {division.value for division in CompetitiveDivisionFilter}

    if unknown := sorted(live - ours):
        fail(
            f"competitive division(s) {unknown} exist on Blizzard but not in "
            "CompetitiveDivision — get_division_from_icon raises ValueError on "
            "every player profile ranked there. Add them to app/domain/enums.py."
        )
    # The other direction is not a failure: a division can outlive its presence
    # in the rates filter, and dropping one we still parse would break profiles
    # rather than fix anything.
    if retired := sorted(ours - live):
        warn(f"we know division(s) {retired} that the rates page no longer offers")

    if not unknown:
        print(f"  checked {len(live)} divisions against the enum")


# ── Hero stats recording ─────────────────────────────────────────────────────
#
# The snapshot_hero_stats cron writes one hero-stats reading per region every
# day at 05:00 UTC. A region that fails is logged and skipped; a day where every
# region fails logs "Recorded 0/3" and moves on. There is no alerting and no
# metrics stack, so nobody sees either — the table just stops growing and the
# first person to notice is a user staring at an empty chart weeks later.
#
# This workflow has no database access, so the table cannot be queried directly.
# The live API is the better probe anyway: it exercises the whole chain (cron
# ran -> storage wrote -> endpoint serves) instead of one table.

# settings.app_base_url is overridable via APP_BASE_URL, so this can be pointed
# at a staging instance without editing the script.
HISTORY_PATH = "/heroes/stats/history"

# The region is only a probe: all three slices are written by the same loop in
# the same job, so if europe stopped, recording stopped.
HISTORY_REGION = "europe"

# Both the snapshot cron and this workflow fire at 05:00 UTC, so today's reading
# may legitimately not exist yet when we look — one day of slack is structural,
# not laxity. The second day absorbs a single failed run (Blizzard down for an
# hour is not a stopped canary). Two consecutive missing days is no longer
# explainable that way, and that is what this fails on. A check that flapped on
# the 05:00 boundary would be muted within a week, which would cost more than
# the day of detection latency this buys.
MAX_SNAPSHOT_AGE_DAYS = 2


def check_hero_stats_recording() -> None:
    """Assert the live API is still serving a recent hero-stats reading."""
    print("=== hero stats recording ===")

    url = f"{settings.app_base_url.rstrip('/')}{HISTORY_PATH}"
    try:
        response = httpx2.get(
            url,
            params={"region": HISTORY_REGION, "limit": 1},
            timeout=TIMEOUT,
            follow_redirects=True,
        )
        response.raise_for_status()
        snapshots = response.json()["snapshots"]
    except (httpx2.HTTPError, ValueError, KeyError) as exc:
        # The canary being unreachable is not the same as recording having
        # stopped, and a failure here would say the wrong thing.
        warn(f"could not read {url}: {exc}")
        return

    if not snapshots:
        # Normal for a while after a deployment: recording starts on the first
        # cron run and there is nothing to backfill. A failure here would be red
        # on day one and muted for good, so this stays a warning permanently.
        warn(
            f"no hero stats recorded yet for {HISTORY_REGION} — expected only "
            "right after a fresh deployment, otherwise recording never started"
        )
        return

    taken_on = date.fromisoformat(snapshots[0]["taken_on"])
    age = (datetime.now(UTC).date() - taken_on).days
    if age > MAX_SNAPSHOT_AGE_DAYS:
        fail(
            f"newest hero stats reading for {HISTORY_REGION} is {taken_on} "
            f"({age} days old) — the daily snapshot_hero_stats job has stopped "
            "recording. Check the worker logs for '[hero stats history]'."
        )
    else:
        print(f"  newest reading for {HISTORY_REGION} is {taken_on} ({age}d old)")


def check_roles() -> None:
    """Parse the roles block off the home page."""
    print("=== roles ===")
    roles = parse_roles_html(fetch(settings.home_path))

    expected = {r.value for r in Role}
    live = {role["key"] for role in roles}
    if live != expected:
        fail(f"roles mismatch: expected {sorted(expected)}, parsed {sorted(live)}")
    else:
        print(f"  parsed {len(roles)} roles")

    if any(not role.get("description") or not role.get("icon") for role in roles):
        fail("some roles parsed without a description or icon")


def main() -> int:
    print(f"Checking {settings.blizzard_host} against the parsers in this repo.\n")

    try:
        heroes = check_heroes()
        check_hero_roles(heroes)
        check_upstream_heroes()
        # Pick a hero Blizzard is currently serving, so a rename cannot make
        # this check fail for the wrong reason.
        if heroes:
            check_hero_detail(min(h["key"] for h in heroes))
        check_roles()
        check_hitpoints_against_patch_notes()
        # One fetch, two checks: the map dropdown and the tier dropdown are on
        # the same server-rendered page.
        rates_html = fetch(RATES_PATH)
        check_maps_in_rotation(rates_html)
        check_competitive_divisions(rates_html)
        check_hero_stats_recording()
    except httpx2.HTTPError as exc:
        # Network trouble is not drift; say so rather than reporting a false
        # positive, but still exit non-zero so the run is not silently green.
        print(f"\n::error::Could not reach Blizzard: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"\n::error::A parser raised {type(exc).__name__}: {exc}")
        print("This usually means Blizzard changed its markup.")
        return 1

    print()
    if warnings:
        print(f"{len(warnings)} warning(s) — no action strictly required.")
    if failures:
        print(f"::error::{len(failures)} drift finding(s) against live Blizzard data.")
        return 1

    print("No drift: the live site still matches what this repo expects.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
