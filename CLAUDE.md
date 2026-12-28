# CLAUDE.md

Guidance for Claude Code (claude.ai/code) in this repository.

**Read [AGENTS.md](./AGENTS.md) first.** It is the detailed and current reference for the
architecture (four DDD layers, dependency direction), the `just` command set, code style, testing
and coverage rules. This file carries only what AGENTS.md does not: what makes this a *fork*, and
how it reaches production.

## This is a deliberately divergent fork

Forked from [TeKrop/overfast-api](https://github.com/TeKrop/overfast-api). Since 2026-08-29 the
divergence is intentional: upstream develops too slowly, and **`app/` is fork-owned** — fixes land
here directly rather than as upstream PRs. The nightly auto-merge workflow and its `.gitattributes`
merge drivers have been removed.

Upstream is still the fastest source of *Blizzard compatibility* — new heroes, maps and competitive
divisions usually ship there within days, and that work is time-critical (a new rank makes
`CompetitiveDivision(...)` raise; a new hero leaves `/heroes` incomplete). Track it as a
**cherry-pick source**, not a merge parent:

```bash
git remote add upstream https://github.com/TeKrop/overfast-api.git  # once
git fetch upstream --no-tags
git log --oneline HEAD..upstream/main -- app/domain/parsers/ app/domain/utils/data/
git cherry-pick <sha>
```

Roughly 20 commits a year are worth taking; the rest of upstream's traffic is dependabot noise.

## Deployment — this repo is live

- **Never push directly to `main`.** A push to `main` runs
  `.github/workflows/release.yaml`: semantic-release → smoke test → zero-downtime SSH deploy to the
  VPS. Always work on a branch and open a PR.
- To redeploy current `main` without a code change, run that workflow manually
  (`workflow_dispatch`) from the Actions tab.
- **Merge one PR at a time, and wait for its Release & Deploy to finish.** semantic-release
  computes the version from the commit it checked out, then refuses to push if `origin/main` moved
  underneath it in the meantime: *"Upstream branch 'origin/main' has changed."* Merging a second PR
  while the first release is still running is enough to trigger that, and the run goes red without
  releasing. The workflow's `concurrency` group serialises *runs*, not your merges, so it does not
  protect against this. Nothing is lost — the next release picks up both commits and still bumps on
  the earlier `feat:` — but you get a red run and no deploy from that merge.
- **Never deploy with `docker compose down`.** It drops the containers and with them the caches:
  valkey loses the API cache and every player profile has to be refetched from Blizzard behind the
  throttle. `scripts/deploy.sh` rolls containers instead and reloads nginx rather than restarting it.

## Verifying changes

AGENTS.md covers `just check` / `just lint` / `just test`. Two extra gates matter here, because unit
tests pass against captured fixtures and prove nothing about the live stack:

```bash
bash scripts/smoke-test.sh        # boots the compose stack, validates the static endpoints
bash scripts/persistence-test.sh  # asserts postgres survives a container lifecycle
```

Match CI exactly when checking locally — it lints and type-checks the **whole
repo**, including `scripts/`, not just `app/`:

```bash
uv run ruff check . && uv run ruff format --check .
POSTGRES_PASSWORD=x uv run ty check .
```

Both run in CI on every PR. Running the suite outside Docker needs `POSTGRES_PASSWORD` —
`app/config.py` builds `Settings` at import time, so pytest fails during collection without it.

## Things that bite

- The taskiq **worker runs the same `app/api/lifespan.py`** as the API process. Anything there that
  touches the shared cache must be guarded with `if not broker.is_worker_process`.
- **Postgres is not only cache.** `static_data` and `player_profiles` are regenerable Blizzard
  content, and `push_subscriptions` and `player_rank_alerts` repair themselves, but
  `player_snapshots` and `hero_stats_snapshots` are history Blizzard cannot hand back: a lost row
  is gone. The volume must stay mounted at `/var/lib/postgresql` — the image declares that
  `VOLUME` and keeps PGDATA below it at `19/docker`, so a mount anywhere else leaves the cluster on
  a throwaway anonymous volume.
- **PGDATA is per major version.** A new postgres major starts on an empty cluster, so never bump it
  without a migration; Dependabot ignores those bumps. `scripts/migrate-postgres-19.sh`
  moves 18 (`postgres-data`) to 19 (`postgres19-data`); the old volume stays only as a rollback. As long
  as it exists, `scripts/check-pg-migration.sh` needs the migration marker in `postgres19-data`, or
  `deploy.sh` stops first. The `pg-data` volume on the VPS is the retired postgres 17 cluster.
- **`/` is a health endpoint, and `/docs` is gone.** The container health checks and
  `scripts/vps/healthcheck.sh` expect a 200 on `/`. `/openapi.json` stays:
  `overwatch_app` generates its API client from it.
- **Hitpoint columns in `heroes.csv` are hand-maintained.** Blizzard publishes them nowhere — grep a
  live hero page for health/armor/shield markup and there is nothing — so they cannot be scraped.
  Use this order of evidence, and never skip a rung:

  1. **Blizzard patch notes** are authoritative and current, but only publish *changes*
     ("Health reduced from 300 to 275"). `scripts/check_blizzard_drift.py` checks these daily and
     fails when a row still holds the pre-patch value. This is the only automated guard.
  2. **The Overwatch wiki infobox** (`overwatch.weirdgloop.org/api.php?action=parse&page=<Hero>`,
     needs a real User-Agent) is the fallback where Blizzard is silent — a new hero's launch values.
     Tanks store the *base* value there; our CSV holds base + 150 for the role-queue passive.
     The `_6v6` columns follow the infobox's `health6v6`/`armor6v6`/`shield6v6`
     fields, which are set only where 6v6 differs. Where one is absent, 6v6 equals
     the 5v5 value, **except tank health**: 6v6 drops the role passive's +150, so
     a tank without `health6v6` gets its base health, not our 5v5 column.
  3. Nothing else. Do not sync from the wiki automatically: it is measurably **stale**. Still true
     on 2026-09-07 — Junkrat reads 250 there against Blizzard's published 200, our value.

     The *incompleteness* half of this argument has expired, and saying so is the point of
     writing it down: on 2026-09-07 all 53 heroes carried health, armor and shield in the
     infobox, Sigma, Zarya and Zenyatta included, where the 2026-08-29 audit found those three
     with no `shields` field at all. All 53 matched our CSV exactly, Junkrat excepted. That
     makes rung 2 a better *cross-check* than it was — one pass, one difference, and the
     difference was the wiki's — but not an auto-sync: a source that agrees 52 times and is
     silently wrong the 53rd is precisely the one a sync ruins you with.

     If you re-run that audit, parse the infobox by brace depth. Several pages nest a
     `{{VA stack}}` whose closing braces sit on their own line; stopping at the first `}}`
     truncates every field below it and reports 36 present fields as absent.

  A value that was never right *and* never changed in a patch is invisible to every gate — D.Mon
  shipped with D.Va's numbers because the row was copy-pasted. Check a new hero against rung 2.
## Data we cannot scrape

Most hero content is scraped live on every cache miss, so it self-corrects. The
hand-maintained parts do not, and they have all rotted at least once. Each one
below names its best available source and what guards it — the honest entries
are the ones that say *nothing does*.

| Data | Source | Guard |
|---|---|---|
| heroes.csv key/name/role | the live heroes page | `check_heroes`, daily |
| heroes.csv hitpoints, 5v5 and `_6v6` | Blizzard patch notes (deltas only, tagged per mode) | `check_hitpoints_against_patch_notes`, daily |
| maps.csv in live rotation (31 of 60) | the rates page map dropdown | `check_maps_in_rotation`, daily |
| maps.csv arcade / retired / workshop / Stadium (28) | wiki only | **nothing** — manual |
| maps.csv location, country_code | wiki infobox `{{flag\|xx}}` | **nothing** — manual, audited once (see below) |
| gamemodes.csv descriptions | none; Blizzard deleted the source | **nothing** — frozen |
| `CompetitiveDivision` enum | the rates page tier dropdown | `check_competitive_divisions`, daily |
| static/maps/*.jpg | none | the route test asserts presence only |
| CSV/asset internal consistency | ourselves | `tests/domain/test_static_data_integrity.py` |

Four things worth knowing before you go looking for a better source:

**Map locations were audited once, on 2026-08-29, and must not be auto-synced.**
All 59 rows were compared against the wiki infobox. 38 matched exactly. Of the
rest, exactly one was a real contradiction — Route 66 read "Albuquerque, New
Mexico" against the wiki's "Deadlock Gorge, Arizona", two mutually exclusive
states. Our value came from an inherited upstream commit with no source at all,
the wiki's cites a 2016 Blizzplanet article, so the wiki won. (The Fandom copy
of that infobox is byte-identical — it is a mirror, not a second opinion.)

Everything else that differed was *not* an error, which is the point:

- Nine rows where the wiki is merely more specific (`Veracruz, Mexico` vs
  `Mexico`). Ours are correct, just coarser.
- Paris, where the wiki says only "France" and **ours is the better value**.
- Three country codes — Antarctic Peninsula, Ecopoint: Antarctica, Practice
  Range — where the wiki flags the *Overwatch organisation* rather than a
  country. Our `AQ`/`CH` are real ISO codes and the column wants ISO.

A sync would have degraded Paris and destroyed three country codes. Compare by
hand, adopt individually.

**Blizzard publishes no map list.** `/en-us/maps/` is an 8 KB shell containing
zero map names, `/en-us/maps/data/` 404s, and the rates JSON only echoes the map
you asked for. The rates *page* is the exception — and only when query
parameters are present, otherwise it serves the same shell.

**Patch notes are not a usable map source.** They announce new maps in twelve
different phrasings across three years, and four maps (Arena Victoriae,
Gogadoro, Place Lacroix, Redwood Dam) were never named in any patch note at all.
A regex over them would miss a third of releases while matching lines like "New
Holiday decorations have been added to the following maps". Hitpoints are
different: there the phrasing is stable *and* the check only fails when our
value equals the published pre-patch one, which no false positive can satisfy.

**The gamemode descriptions came from Blizzard and no longer can.** Until commit
`28ffc84` they were scraped from a carousel on the Overwatch homepage; Blizzard
removed it around December 2024. Nine of the thirteen are still Blizzard's
wording, four never had any. They are ours now — edit them as prose, and do not
go looking for the page.

- The **domain layer must stay framework-agnostic** — `fastapi` is a banned import there, enforced
  by ruff's `TID251`.
