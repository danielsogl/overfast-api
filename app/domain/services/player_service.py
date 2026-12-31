"""Player domain service — career, stats, summary, and search"""

import asyncio
import re
import time
from collections import Counter, OrderedDict
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, Never, cast
from urllib.parse import quote

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from app.domain.ports import StoragePort

from app.config import settings
from app.domain.enums import HeroKeyCareerFilter, PlayerGamemode, PlayerPlatform
from app.domain.exceptions import (
    ParserBlizzardError,
    ParserInternalError,
    ParserParsingError,
)
from app.domain.models.player import (
    BlizzardSearchPlayer,
    PlayerIdentity,
    PlayerProfileData,
)
from app.domain.parsers import DATA_VERSION
from app.domain.parsers.player_career_stats import process_career_stats
from app.domain.parsers.player_profile import (
    extract_name_from_profile_html,
    fetch_player_html,
    filter_all_stats_data,
    filter_stats_by_query,
    is_expected_html_locale,
    parse_player_profile_html,
)
from app.domain.parsers.player_search import (
    build_player_search_result,
    fetch_player_search_json,
    transform_player_search_results,
)
from app.domain.parsers.player_snapshot import (
    build_player_sessions,
    build_player_snapshot,
    diff_player_snapshots,
)
from app.domain.parsers.player_stats import process_player_stats_summary
from app.domain.parsers.player_summary import (
    fetch_player_summary_json,
    parse_player_summary_json,
)
from app.domain.parsers.utils import (
    is_blizzard_id,
    match_player_by_blizzard_id,
    parse_html_root,
)
from app.domain.services.base_service import BaseService, SwrResult
from app.infrastructure.logger import logger

# Parsing one stored profile costs 10-20ms of blocking CPU (roughly half lexbor
# DOM build, half tree walk). ``player_profiles.parsed`` now carries that result
# across restarts and processes, so the common read path (``_parse_stored``)
# takes it straight from storage and never calls into this cache at all.
#
# What is left for this cache to do: a stored row can still need a *reparse* —
# missing ``parsed``, or a ``data_version`` behind ``PARSER_VERSION`` after a
# parser change — and ``_parse_stored`` writes the result back so it happens at
# most once per row. This cache only guards that narrow reparse path: repeated
# hits on the same stale row within one process (concurrent requests racing
# ahead of the write-back landing, or the write-back itself failing) reuse the
# same parse instead of redoing the CPU work each time.
#
# Keying on ``updated_at`` is what makes it safe: a background refresh writes a
# new timestamp and misses the cache, and a restart starts empty so parser
# changes take effect immediately — the same property ``_serve_from_storage``
# relies on for static data.
#
# ponytail: process-local OrderedDict, not Valkey. There is one app process and
# no `await` in the lookup, so it needs no lock. Move it to Valkey only if the
# app is ever scaled past one process AND the hit rate proves worth a round-trip.
_PARSED_PROFILE_CACHE: OrderedDict[tuple[str, int], PlayerProfileData] = OrderedDict()
_PARSED_PROFILE_CACHE_MAXSIZE = 16


def parse_stored_profile(
    player_id: str,
    updated_at: int,
    html: str,
    player_summary: BlizzardSearchPlayer,
) -> PlayerProfileData:
    """Parse a stored profile needing a reparse, memoising the result.

    Only reached when the stored row has no usable ``parsed`` payload (see
    ``PlayerService._parse_stored``) — a normal storage hit never calls this.

    The returned dict is **shared between callers — treat it as read-only.**
    Three consumers pass nested parts of it straight through to the response
    (``summary``, per-platform stats, per-hero career stat lists), so mutating
    it in place would corrupt every later cache hit.
    """
    key = (player_id, updated_at)
    if (cached := _PARSED_PROFILE_CACHE.get(key)) is not None:
        _PARSED_PROFILE_CACHE.move_to_end(key)
        return cached

    parsed = parse_player_profile_html(html, player_summary)
    _PARSED_PROFILE_CACHE[key] = parsed
    if len(_PARSED_PROFILE_CACHE) > _PARSED_PROFILE_CACHE_MAXSIZE:
        _PARSED_PROFILE_CACHE.popitem(last=False)
    return parsed


def clear_parsed_profile_cache() -> None:
    """Drop all memoised profiles (tests)."""
    _PARSED_PROFILE_CACHE.clear()


# A cold player costs at least two Blizzard requests (identity search, then the
# profile page), and they all queue behind the same throttle. Without this, ten
# concurrent requests for one uncached player fire twenty, each slower than the
# last as the throttle paces them — and nineteen are redundant, because the
# first one stores the profile every later request could have read.
_INFLIGHT_LOCKS: dict[str, asyncio.Lock] = {}
_INFLIGHT_WAITERS: Counter[str] = Counter()


@asynccontextmanager
async def single_flight(key: str) -> AsyncGenerator[None]:
    """Serialise concurrent work for *key*, dropping the lock when nobody waits.

    Callers must re-check their data source after acquiring: the point is that
    the holder ahead of them has usually already produced it.
    """
    lock = _INFLIGHT_LOCKS.setdefault(key, asyncio.Lock())
    _INFLIGHT_WAITERS[key] += 1
    try:
        async with lock:
            yield
    finally:
        _INFLIGHT_WAITERS[key] -= 1
        if _INFLIGHT_WAITERS[key] <= 0:
            del _INFLIGHT_WAITERS[key]
            _INFLIGHT_LOCKS.pop(key, None)


def clear_inflight_locks() -> None:
    """Drop all in-flight locks (tests)."""
    _INFLIGHT_LOCKS.clear()
    _INFLIGHT_WAITERS.clear()


# Not-found checks after which a watched player is polled once a day only.
_UNKNOWN_CHECKS_BEFORE_DAILY_POLL = 5
_DAILY_POLL_BEFORE_HOUR = 4


async def canonical_player_id(storage: StoragePort, player_id: str) -> str:
    """Resolve *player_id* to the id the snapshot series is keyed on.

    A player can be requested as a BattleTag or as a Blizzard ID, and on the
    storage fast path the BattleTag is never resolved — so without this both
    spellings would grow their own half of the same history. The Blizzard ID
    wins because it is the only stable one: a BattleTag can be changed.
    """
    if is_blizzard_id(player_id):
        return player_id
    return await storage.get_player_id_by_battletag(player_id) or player_id


# Default lookback for /stats/diff: "what changed since yesterday" is the
# question the endpoint exists to answer.
_DEFAULT_DIFF_WINDOW = 86400

# Shared bound for /stats/diff and /sessions, whose snapshots list otherwise
# has no upper limit: /stats/diff reads a window's worth of snapshots to find
# its oldest entry, though only the two ends are compared; /sessions walks the
# whole list. 500 versions in one read would mean Blizzard republished the
# profile every few minutes for the whole period; capping here keeps one query
# bounded instead of adding an ascending-order variant to the port for a case
# that does not occur.
_DIFF_SNAPSHOT_LIMIT = 500

# A search input with a discriminator ("Name-1234") names exactly one account.
_BATTLETAG_PATTERN = re.compile(r"[^-]+-\d+")

# How people type the separator: "Name#1234" (full-width on Chinese and Japanese
# keyboards), with spaces around it, or just "Name 1234". A name has no spaces.
# Runs of whitespace are collapsed first, which keeps the match linear.
_TYPED_SEPARATOR = re.compile(r" ?[-#\uff03] ?| (?=\d{4,}$)")

# Blizzard's career URLs match the BattleTag name case-sensitively, its name
# search does not. How many other spellings from the search to try after the
# typed one 404s: each is one more Blizzard request.
_MAX_CASING_RETRIES = 3


def _has_profile_content(html: str) -> bool:
    """False for Blizzard's page for an unknown BattleTag."""
    try:
        parse_html_root(html)
    except ParserParsingError:
        return False
    return True


class PlayerService(BaseService):
    """Domain service for all player-related endpoints.

    Wraps identity resolution, persistent storage profile caching, and SWR staleness logic
    that was previously scattered across multiple controllers.
    """

    # ------------------------------------------------------------------
    # Search  (Valkey-only, no persistent storage, no SWR)
    # ------------------------------------------------------------------

    async def search_players(
        self,
        name: str,
        order_by: str,
        offset: int,
        limit: int,
        cache_key: str,
    ) -> tuple[dict, int]:
        """Search for players by name — Valkey-only cache, no persistent storage.

        Returns the result and how many seconds it may be cached.

        A full BattleTag resolves to that one account. Blizzard's name search
        cannot do it: its payload has no discriminator, it holds public
        profiles only, and it stops at 100 accounts — so "Alex-1234" used to
        come back as up to 100 indistinguishable "Alex" rows, without the
        user's own account whenever it was private or past the cap.
        """
        name = _TYPED_SEPARATOR.sub("-", " ".join(name.split()))
        cache_ttl = settings.search_account_path_cache_timeout
        try:
            json_data = await fetch_player_search_json(self.blizzard_client, name)
            exact = None
            battletag_found = None
            if _BATTLETAG_PATTERN.fullmatch(name):
                try:
                    exact = await self._search_exact_battletag(name, json_data)
                    battletag_found = exact is not None
                except Exception as exc:  # noqa: BLE001
                    logger.info("Exact BattleTag lookup failed for {}: {}", name, exc)
                    # The name list below may lack the account asked for, so the
                    # next search has to try again.
                    cache_ttl = 0
            data = (
                {"total": 1, "results": [exact][offset : offset + limit]}
                if exact
                else build_player_search_result(
                    json_data, name, order_by, offset, limit
                )
            )
            data["battletag_found"] = battletag_found
        except ParserParsingError as exc:
            search_name = name.split("-", 1)[0]
            blizzard_url = (
                f"{settings.blizzard_host}{settings.search_account_path}/{search_name}/"
            )
            raise ParserInternalError(blizzard_url, exc) from exc

        if cache_ttl:
            await self._update_api_cache(cache_key, data, cache_ttl)
        return data, cache_ttl

    async def _search_exact_battletag(
        self, battletag: str, search_json: list[dict]
    ) -> dict | None:
        """The search result for exactly *battletag*, None if it is unknown."""
        _, blizzard_id, resolved = await self._fetch_career_any_casing(
            battletag, search_json
        )
        if blizzard_id is None:
            return None

        match = match_player_by_blizzard_id(search_json, blizzard_id)
        if match is not None:
            return transform_player_search_results([match])[0]

        # Private, or beyond the 100 accounts the name search returns: the
        # career page proves the account exists, the rest is unknown.
        player_id = blizzard_id.replace("|", "%7C")
        return {
            "player_id": player_id,
            "name": resolved.split("-", 1)[0],
            "avatar": None,
            "namecard": None,
            "title": None,
            "career_url": f"{settings.app_base_url}/players/{player_id}",
            "blizzard_id": player_id,
            "last_updated_at": None,
            "is_public": None,
        }

    async def _fetch_career_any_casing(
        self, battletag: str, search_json: list[dict]
    ) -> tuple[str, str | None, str]:
        """Fetch the career page of *battletag*, correcting the name's casing.

        Returns ``(html, blizzard_id, battletag as Blizzard spells it)``.
        ``blizzard_id`` is None when no spelling resolved; the HTML is then
        Blizzard's not-found page for the typed spelling.

        Blizzard redirects any BattleTag, known or not, to a Blizzard ID; an
        unknown one lands on a page without profile content. The match is
        case-sensitive: "tekrop-2217" is not found where "TeKrop-2217" is.
        The name search is case-insensitive, so the spellings it returns are
        the candidates to retry.
        """
        # A bare name (no discriminator) is fetched once, as typed.
        name, separator, discriminator = battletag.partition("-")
        others = dict.fromkeys(
            player["name"]
            for player in search_json
            if separator
            and isinstance(player.get("name"), str)
            and player["name"] != name
            and player["name"].casefold() == name.casefold()
        )
        first: tuple[str, str | None, str] | None = None
        for casing in [name, *list(others)[:_MAX_CASING_RETRIES]]:
            candidate = f"{casing}{separator}{discriminator}"
            html, blizzard_id = await fetch_player_html(self.blizzard_client, candidate)
            if blizzard_id is not None and _has_profile_content(html):
                if casing != name:
                    logger.info("Resolved {} as {}", battletag, candidate)
                return html, blizzard_id, candidate
            first = first or (html, None, battletag)
        return cast("tuple[str, str | None, str]", first)

    # ------------------------------------------------------------------
    # Player summary  (GET /players/{player_id}/summary)
    # ------------------------------------------------------------------

    async def get_player_summary(
        self,
        player_id: str,
        cache_key: str,
        max_serve_age: int | None = None,
    ) -> SwrResult[dict]:
        """Return player summary (name, avatar, competitive ranks, …)."""

        def extract(profile: PlayerProfileData) -> dict:
            # profile["summary"] is a PlayerProfileSummary, a TypedDict — the
            # response layer takes it as a plain dict, same as every other
            # extract() below.
            return cast("dict", profile.get("summary") or {})

        return await self._execute_player_request(
            player_id, cache_key, extract, max_serve_age
        )

    # ------------------------------------------------------------------
    # Player career  (GET /players/{player_id})
    # ------------------------------------------------------------------

    async def get_player_career(
        self,
        player_id: str,
        gamemode: PlayerGamemode | None,
        platform: PlayerPlatform | None,
        cache_key: str,
    ) -> SwrResult[dict]:
        """Return full player data: summary + stats."""

        def extract(profile: PlayerProfileData) -> dict:
            return {
                "summary": profile.get("summary") or {},
                "stats": filter_all_stats_data(
                    profile.get("stats") or {}, platform, gamemode
                ),
            }

        return await self._execute_player_request(player_id, cache_key, extract)

    # ------------------------------------------------------------------
    # Background refresh  (worker only — bypasses storage fast-path)
    # ------------------------------------------------------------------

    async def refresh_player_profile(self, player_id: str) -> None:
        """Unconditionally fetch fresh player data from Blizzard and persist it.

        Unlike the public endpoint methods, this method bypasses
        ``_get_stored_profile`` entirely, so the worker always
        issues a live Blizzard request regardless of how recently the
        profile was last stored.  This prevents the background refresh
        task from silently no-oping when the stored profile is still
        within the staleness threshold.

        After updating persistent storage, all existing API cache keys for this
        player are deleted.  The next request will find a cache miss, hit the
        storage fast-path (profile is now fresh), compute the correct data slice,
        and repopulate the cache — without touching Blizzard.
        """
        identity = PlayerIdentity()
        try:
            identity = await self._resolve_player_identity(player_id)
            effective_id = identity.blizzard_id or player_id
            html = await self._get_player_html(
                effective_id, identity, force_update=True
            )
            # The worker is the only writer for a player nobody is requesting
            # right now, so without parsing here their series would simply stop.
            # The parse is guarded separately: a markup break must cost the
            # snapshot, not the refresh that already succeeded.
            try:
                parsed = parse_player_profile_html(html, identity.player_summary)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[history] Could not parse profile of {} for a snapshot: {}",
                    player_id,
                    exc,
                )
            else:
                await self._store_snapshot(effective_id, parsed)
                # Same parse, reused for storage too — so the next request for
                # this player reads it back instead of reparsing the HTML
                # ``_get_player_html`` just persisted.
                await self._write_back_parsed(effective_id, parsed)
                await self._forget_unknown_player(player_id, effective_id)
            await self._evict_player_cache_keys(player_id)
        except Exception as exc:  # noqa: BLE001
            await self._handle_player_exceptions(exc, player_id, identity)

    async def _evict_player_cache_keys(self, player_id: str) -> None:
        """Delete all API cache keys for *player_id* from Valkey.

        Uses a glob scan so every endpoint/parameter combination is cleared
        without needing to enumerate them explicitly.  The next request for
        each key will hit the storage fast-path and repopulate the cache.

        The id is percent-encoded first because that is the form the keys are
        stored under: ``build_cache_key`` keys on the *raw* request path, while
        ``player_id`` arrives here decoded from the path parameter.  Blizzard
        IDs contain a ``|``, so without this the glob read
        ``/players/abc|def*`` and never matched the stored
        ``/players/abc%7Cdef/summary`` — every Blizzard-ID player kept serving
        the pre-refresh payload until its TTL ran out, which is precisely the
        window this eviction exists to close.  BattleTags are unaffected by the
        quoting, so one call covers both id forms.

        Both *spellings* of the player are evicted, not just the one the
        refresh was triggered with: either identifier reaches the same profile,
        so ``/players/TeKrop-2217/summary`` and
        ``/players/abc%7Cdef/summary`` can both be cached, and clearing one
        left the other serving the pre-refresh payload until its TTL ran out.
        """
        ids = [player_id]
        counterpart = await self._counterpart_player_id(player_id)
        if counterpart and counterpart != player_id:
            ids.append(counterpart)

        keys: list[str] = []
        for pid in ids:
            pattern = f"{settings.api_cache_key_prefix}:/players/{quote(pid, safe='')}*"
            keys.extend(await self.cache.scan_keys(pattern))

        if keys:
            # One round-trip, not one per key: this runs after every completed
            # player refresh, and a busy profile has a key per endpoint and
            # query-parameter combination.
            await self.cache.delete(*keys)
            logger.debug(
                "[refresh] Evicted {} cache key(s) for {}", len(keys), player_id
            )

    async def _counterpart_player_id(self, player_id: str) -> str | None:
        """Return the other identifier the same player may be cached under.

        The mapping is already in storage, so no extra data is needed: a
        profile row carries its ``battletag``, and the battletag index carries
        the Blizzard ID.

        Returns ``None`` when nothing is recorded — a player only ever
        requested one way is the normal case, not an error — and also when
        storage fails: this runs after a *completed* refresh, so an
        infrastructure hiccup must cost the second glob, never the eviction.
        """
        try:
            if is_blizzard_id(player_id):
                profile = await self.storage.get_player_profile(player_id)
                return (profile or {}).get("battletag")
            return await self.storage.get_player_id_by_battletag(player_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[refresh] Could not resolve the other id form of {}: {}",
                player_id,
                exc,
            )
            return None

    # ------------------------------------------------------------------
    # Player stats  (GET /players/{player_id}/stats)
    # ------------------------------------------------------------------

    async def get_player_stats(
        self,
        player_id: str,
        gamemode: PlayerGamemode,
        platform: PlayerPlatform | None,
        hero: HeroKeyCareerFilter | None,
        cache_key: str,
    ) -> SwrResult[dict]:
        """Return player stats with category labels."""

        def extract(profile: PlayerProfileData) -> dict:
            return filter_stats_by_query(
                profile.get("stats") or {}, gamemode, platform, hero
            )

        return await self._execute_player_request(player_id, cache_key, extract)

    # ------------------------------------------------------------------
    # Player stats summary  (GET /players/{player_id}/stats/summary)
    # ------------------------------------------------------------------

    async def get_player_stats_summary(
        self,
        player_id: str,
        gamemode: PlayerGamemode | None,
        platform: PlayerPlatform | None,
        cache_key: str,
        max_serve_age: int | None = None,
    ) -> SwrResult[dict]:
        """Return player statistics summary (winrate, kda, …)."""

        def extract(profile: PlayerProfileData) -> dict:
            # process_player_stats_summary is owned by another module and
            # takes a bare dict — PlayerProfileData is one at runtime.
            return process_player_stats_summary(profile, gamemode, platform)

        return await self._execute_player_request(
            player_id, cache_key, extract, max_serve_age
        )

    # ------------------------------------------------------------------
    # Player career stats  (GET /players/{player_id}/stats/career)
    # ------------------------------------------------------------------

    async def get_player_career_stats(
        self,
        player_id: str,
        gamemode: PlayerGamemode,
        platform: PlayerPlatform | None,
        hero: HeroKeyCareerFilter | None,
        cache_key: str,
    ) -> SwrResult[dict]:
        """Return player career stats (no labels)."""

        def extract(profile: PlayerProfileData) -> dict:
            # process_career_stats is owned by another module and takes a
            # bare dict — PlayerProfileData is one at runtime.
            return process_career_stats(profile, gamemode, platform, hero)

        return await self._execute_player_request(player_id, cache_key, extract)

    # ------------------------------------------------------------------
    # Snapshot history  (GET /players/{player_id}/history)
    # ------------------------------------------------------------------

    async def get_player_history(
        self,
        player_id: str,
        cache_key: str,
        since: int | None = None,
        limit: int = 100,
    ) -> SwrResult[dict]:
        """Return the player's stored snapshot series, newest first.

        The live profile is requested first so that "now" is always the head of
        the series and the profile stays warm — otherwise a client polling only
        this endpoint would watch its own history go stale.
        """
        is_stale, age = await self._warm_player_profile(player_id)
        snapshots = await self.storage.get_player_snapshots(
            await canonical_player_id(self.storage, player_id),
            since=since,
            limit=limit,
        )

        data = {"snapshots": snapshots}
        await self._update_api_cache(
            cache_key, data, settings.career_path_cache_timeout
        )
        return SwrResult(data, is_stale, age)

    # ------------------------------------------------------------------
    # Snapshot diff  (GET /players/{player_id}/stats/diff)
    # ------------------------------------------------------------------

    async def get_player_stats_diff(
        self,
        player_id: str,
        cache_key: str,
        since: int | None = None,
    ) -> SwrResult[dict]:
        """Compare the newest snapshot against the last one before *since*.

        A snapshot is only written when the profile changed, so the first one
        inside the window already holds that window's first games. Without an
        older one, the oldest inside the window is the baseline.

        ``since`` defaults to 24 hours ago. A player with no history yet gets an
        empty diff rather than a 404 — "nothing recorded" is a state to render,
        not an error.
        """
        is_stale, age = await self._warm_player_profile(player_id)
        if since is None:
            since = int(time.time()) - _DEFAULT_DIFF_WINDOW
        snapshots = await self.storage.get_player_snapshots(
            await canonical_player_id(self.storage, player_id),
            limit=_DIFF_SNAPSHOT_LIMIT,
        )
        window = [s for s in snapshots if s["taken_at"] >= since]
        # Newest first, so the entry after the window is the baseline. An empty
        # window stays empty: nothing changed since then.
        if window:
            window = snapshots[: len(window) + 1]

        data = {"since": since, **diff_player_snapshots(window)}
        await self._update_api_cache(
            cache_key, data, settings.career_path_cache_timeout
        )
        return SwrResult(data, is_stale, age)

    # ------------------------------------------------------------------
    # Inferred sessions  (GET /players/{player_id}/sessions)
    # ------------------------------------------------------------------

    async def get_player_sessions(
        self,
        player_id: str,
        cache_key: str,
        limit: int = 10,
    ) -> SwrResult[dict]:
        """Group the player's recorded snapshots into inferred play sessions.

        Reads the same snapshot series ``/history`` and ``/stats/diff`` do —
        see ``build_player_sessions`` for how a session is inferred from gaps
        between recorded profile versions.
        """
        is_stale, age = await self._warm_player_profile(player_id)
        snapshots = await self.storage.get_player_snapshots(
            await canonical_player_id(self.storage, player_id),
            limit=_DIFF_SNAPSHOT_LIMIT,
        )

        data = {"sessions": build_player_sessions(snapshots, limit)}
        await self._update_api_cache(
            cache_key, data, settings.career_path_cache_timeout
        )
        return SwrResult(data, is_stale, age)

    async def _warm_player_profile(self, player_id: str) -> tuple[bool, int]:
        """Run the normal player request for its side effects only.

        Returns the SWR ``(is_stale, age)`` pair so the history endpoints report
        the same freshness as their siblings. ``cache_key=None`` keeps the
        scaffold from writing this discarded payload over the caller's key.
        """
        _, is_stale, age = await self._execute_player_request(
            player_id, None, lambda _parsed: {}
        )
        return is_stale, age

    async def _store_snapshot(self, player_id: str, parsed: PlayerProfileData) -> None:
        """Record one point of the player's history, if it is a new version.

        Never raises. History is a by-product of serving a profile we fetched
        anyway; a storage hiccup must cost the row, not the response.
        """
        try:
            # build_player_snapshot is owned by another module and takes a
            # bare dict — PlayerProfileData is one at runtime.
            snapshot = build_player_snapshot(parsed)
            if snapshot is None:
                return

            summary = parsed.get("summary") or {}
            # Blizzard's own version stamp — the series key, and what makes the
            # insert idempotent across the many endpoints serving one profile.
            last_updated = summary.get("last_updated_at")
            if not last_updated:
                return

            await self.storage.add_player_snapshot(
                await canonical_player_id(self.storage, player_id),
                int(last_updated),
                snapshot,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[history] Failed to store snapshot for {}: {}", player_id, exc
            )

    # ------------------------------------------------------------------
    # Core request execution — universal scaffold
    # ------------------------------------------------------------------

    async def _execute_player_request(
        self,
        player_id: str,
        cache_key: str | None,
        data_factory: Callable[[PlayerProfileData], dict],
        max_serve_age: int | None = None,
    ) -> SwrResult[dict]:
        """Resolve identity → get HTML → parse → compute data → update cache → return.

        Fast path: if persistent storage has a profile no older than
        ``max_serve_age`` (default ``player_max_serve_age``), all Blizzard
        calls are skipped and the stored profile is used directly.
        """
        revalidate = max_serve_age is not None
        if max_serve_age is None:
            max_serve_age = settings.player_max_serve_age
        identity = PlayerIdentity()
        effective_id = player_id
        data: dict = {}
        age: int = 0
        stored_at: int | None = None

        try:
            profile, age = await self._get_stored_profile(player_id)

            if profile is not None and age <= max_serve_age:
                # Served whatever its age inside the ceiling, and that is the
                # point. Past player_staleness_threshold this used to hand back
                # None and drop into the Blizzard fetch below, so the first
                # request for a profile nobody had asked about in an hour paid
                # the full throttled round-trip — measured at 3.5s against
                # production, versus 0.21s once the profile was warm.
                #
                # Serving it stale costs the caller nothing it can see: the
                # freshness the app displays is Blizzard's own last_updated_at,
                # carried inside the profile, which a refetch of an unchanged
                # profile would not move either. Our staleness is reported
                # honestly in the Age header, and _check_player_staleness below
                # enqueues the refresh that makes the next request current.
                stored_at = profile["updated_at"]
                effective_id = profile["player_id"]
                logger.info(
                    "Serving stored profile for {} ({}s old) — no Blizzard call",
                    player_id,
                    age,
                )
                parsed = await self._parse_stored(profile)
            else:
                # Single-flight: the lock is held across the Blizzard round-trip
                # on purpose. Waiters would otherwise queue behind the throttle
                # anyway, and this way they get the stored profile instead of
                # firing their own redundant fetch.
                async with single_flight(player_id):
                    profile, age = await self._get_stored_profile(player_id)
                    if profile is not None and age <= max_serve_age:
                        stored_at = profile["updated_at"]
                        effective_id = profile["player_id"]
                        logger.info(
                            "Profile for {} was fetched by a concurrent request "
                            "while waiting — skipping Blizzard",
                            player_id,
                        )
                        parsed = await self._parse_stored(profile)
                    else:
                        # An explicit revalidation (max_serve_age set by the
                        # caller) still asks Blizzard, as it does in nginx.
                        if not revalidate:
                            await self._raise_if_cooling_down(player_id)
                        identity = await self._resolve_player_identity(player_id)
                        effective_id = identity.blizzard_id or player_id
                        html = await self._get_player_html(effective_id, identity)
                        # ponytail: not memoised — a cold fetch parses once
                        # anyway, and the next endpoint reads the profile back
                        # from storage with the authoritative ``updated_at``.
                        parsed = parse_player_profile_html(
                            html, identity.player_summary
                        )
                        # Persist the parse alongside the HTML ``_get_player_html``
                        # already wrote, so the very next read needs no parse.
                        await self._write_back_parsed(effective_id, parsed)
                        await self._forget_unknown_player(player_id, effective_id)
                        # The data is now as fresh as it gets. _get_fresh_stored
                        # _profile reports the *stored* age even when it hands
                        # back None, so leaving it meant _check_player_staleness
                        # still saw the pre-fetch age, marked this response
                        # stale, and had the caller enqueue a background refresh
                        # that fetched the very page just fetched — two Blizzard
                        # round-trips behind the throttle instead of one.
                        age = 0

            # Both branches above converge here, and the insert is keyed on the
            # profile version, so a storage hit re-records nothing while a fresh
            # fetch appends exactly one row.
            await self._store_snapshot(effective_id, parsed)

            data = data_factory(parsed)

        except Exception as exc:  # noqa: BLE001
            await self._handle_player_exceptions(exc, player_id, identity)

        is_stale = self._check_player_staleness(age)
        if cache_key is not None:
            await self._update_api_cache(
                cache_key,
                data,
                settings.career_path_cache_timeout,
                stored_at=stored_at,
                staleness_threshold=settings.player_staleness_threshold,
                stale_while_revalidate=settings.stale_cache_timeout if is_stale else 0,
            )
        if is_stale:
            await self._enqueue_refresh("player_profile", player_id)
        return SwrResult(data, is_stale, age)

    # ------------------------------------------------------------------
    # Profile caching helpers
    # ------------------------------------------------------------------

    async def _parse_stored(self, profile: dict) -> PlayerProfileData:
        """Use the row's stored parse when current, else parse once and write it back.

        A storage hit whose ``parsed`` payload is already stamped with the
        current ``PARSER_VERSION`` needs no CPU at all — the JSONB round-trip
        already did the work. Anything else (a row written before the
        ``parsed`` column existed, or one stamped by an older parser version)
        is parsed here exactly once and persisted, so the *next* read for this
        ``updated_at`` hits the fast path above. A parser version bump takes
        effect on the very next request for each player, the same property
        ``_serve_from_storage`` relies on for static data.

        The returned dict is shared/read-only — see ``parse_stored_profile``.
        """
        if (
            profile.get("parsed") is not None
            and profile.get("data_version") == DATA_VERSION
        ):
            return profile["parsed"]

        parsed = parse_stored_profile(
            profile["player_id"],
            profile["updated_at"],
            profile["profile"],
            profile["summary"],
        )
        await self._write_back_parsed(profile["player_id"], parsed)
        return parsed

    async def _write_back_parsed(
        self, player_id: str, parsed: PlayerProfileData
    ) -> None:
        """Persist a freshly-parsed profile so the next read needs no parse.

        Never raises: this is a caching optimisation riding along with a
        request or a background refresh that has already succeeded, so a
        storage hiccup here must not fail either one.
        """
        try:
            # StoragePort.set_player_profile_parsed takes a bare dict —
            # PlayerProfileData is one at runtime.
            await self.storage.set_player_profile_parsed(
                player_id, cast("dict", parsed), data_version=DATA_VERSION
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[player] Could not write back parsed profile for {}: {}",
                player_id,
                exc,
            )

    async def get_player_profile_cache(self, player_id: str) -> dict | None:
        """Get player profile from persistent storage."""
        profile = await self.storage.get_player_profile(player_id)
        if not profile:
            return None

        return {
            "player_id": player_id,
            "profile": profile["html"],
            "parsed": profile.get("parsed"),
            "data_version": profile.get("data_version"),
            "summary": profile["summary"],
            "battletag": profile.get("battletag"),
            "name": profile.get("name"),
            "updated_at": profile.get("updated_at", 0),
        }

    async def update_player_profile_cache(
        self,
        player_id: str,
        player_summary: BlizzardSearchPlayer,
        html: str,
        battletag: str | None = None,
        name: str | None = None,
    ) -> None:
        """Store player profile in persistent storage."""
        await self.storage.set_player_profile(
            player_id=player_id,
            html=html,
            # StoragePort takes a bare dict — BlizzardSearchPlayer is one at
            # runtime.
            summary=cast("dict", player_summary) or None,
            battletag=battletag,
            name=name,
        )

    def _check_player_staleness(self, age: int) -> bool:
        """Return True when the stored profile is old enough to warrant a background pre-refresh.

        Applies SWR semantics: if the profile was served from persistent storage
        (``age > 0``) and has consumed at least half its staleness window, the response
        is marked stale so the caller enqueues a background refresh.  This keeps profiles
        pre-warmed and avoids a synchronous Blizzard call on the next request.

        ``age == 0`` means we just fetched fresh data from Blizzard — never stale.

        The SWR lifecycle for a player profile across the two threshold values:

        - ``0 ≤ age < threshold // 2``  — fresh; served from storage, no refresh enqueued.
        - ``threshold // 2 ≤ age < threshold``  — stale window: served from storage *and*
          a background refresh is enqueued so the next request finds a warm profile.
        - ``age ≥ threshold``  — still served from storage, still enqueuing a
          refresh. The request only falls through to a synchronous Blizzard
          fetch once ``age`` passes ``player_max_serve_age``, or when nothing is
          stored at all.

        Note this method decides only whether to *enqueue a refresh*, not
        whether to serve. That call belongs to ``_execute_player_request``,
        which weighs the age against ``player_max_serve_age``.
        """
        if age == 0:
            return False
        swr_threshold = settings.player_staleness_threshold // 2
        return age >= swr_threshold

    async def _get_stored_profile(self, player_id: str) -> tuple[dict | None, int]:
        """Return ``(profile, age_seconds)`` for whatever is stored, or ``(None, 0)``.

        Age is reported, never judged: the caller decides what is too old to
        serve. This used to withhold anything past
        ``player_staleness_threshold``, which is what sent those requests into a
        blocking Blizzard fetch — see ``_execute_player_request``.

        For BattleTag inputs, resolves to a Blizzard ID via the stored mapping
        before fetching the profile. Returns ``(None, 0)`` when no mapping exists
        or the profile is absent — the one case where there is genuinely nothing
        to serve.

        See ``_check_player_staleness`` for the full SWR lifecycle description.
        """
        if is_blizzard_id(player_id):
            blizzard_id = player_id
        else:
            blizzard_id = await self.storage.get_player_id_by_battletag(player_id)
            if not blizzard_id:
                return None, 0

        profile = await self.get_player_profile_cache(blizzard_id)
        # A localised page stored before the locale check existed: refetch.
        if not profile or not is_expected_html_locale(profile["profile"]):
            return None, 0

        age = int(time.time()) - profile["updated_at"]
        return profile, age

    async def _get_player_html(
        self,
        effective_id: str,
        identity: PlayerIdentity,
        *,
        force_update: bool = False,
    ) -> str:
        """Return player HTML, always storing fresh HTML in persistent storage.

        Priority order:
        1. ``identity.cached_html`` — fetched during identity resolution; store and return.
        2. persistent storage hit with matching ``lastUpdated`` — the profile hasn't changed
           on Blizzard's side, so there is no need to re-fetch the HTML page.  When
           ``force_update=True`` (background worker), ``update_player_profile_cache`` is
           called with the existing HTML to bump ``updated_at`` and reset the staleness clock.
           Battletag is backfilled in either case when it was previously missing.
        3. Fetch from Blizzard, store, return.
        """
        if identity.cached_html:
            name = extract_name_from_profile_html(
                identity.cached_html
            ) or identity.player_summary.get("name")
            await self.update_player_profile_cache(
                effective_id,
                identity.player_summary,
                identity.cached_html,
                identity.battletag_input,
                name,
            )
            return identity.cached_html

        player_cache = await self.get_player_profile_cache(effective_id)
        if (
            player_cache is not None
            and identity.player_summary
            and player_cache["summary"].get("lastUpdated")
            == identity.player_summary.get("lastUpdated")
            and is_expected_html_locale(player_cache["profile"])
        ):
            html = cast("str", player_cache["profile"])
            if force_update or (
                identity.battletag_input and not player_cache.get("battletag")
            ):
                await self.update_player_profile_cache(
                    effective_id,
                    identity.player_summary,
                    html,
                    identity.battletag_input,
                    player_cache.get("name"),
                )
            return html

        html, _ = await fetch_player_html(self.blizzard_client, effective_id)
        name = extract_name_from_profile_html(html) or identity.player_summary.get(
            "name"
        )
        await self.update_player_profile_cache(
            effective_id,
            identity.player_summary,
            html,
            identity.battletag_input,
            name,
        )
        return html

    # ------------------------------------------------------------------
    # Identity resolution
    # ------------------------------------------------------------------

    async def _resolve_player_identity(self, player_id: str) -> PlayerIdentity:
        """Resolve BattleTag or Blizzard ID to a canonical ``PlayerIdentity``."""
        logger.info("Retrieving Player Summary...")
        if is_blizzard_id(player_id):
            return await self._resolve_blizzard_id_identity(player_id)
        return await self._resolve_battletag_identity(player_id)

    async def _resolve_blizzard_id_identity(self, player_id: str) -> PlayerIdentity:
        """Resolve a raw Blizzard ID via reverse enrichment."""
        logger.info("Player ID is a Blizzard ID — attempting reverse enrichment")
        player_summary, html = await self._enrich_from_blizzard_id(player_id)
        return PlayerIdentity(
            blizzard_id=player_id,
            player_summary=player_summary,
            cached_html=html,
        )

    async def _resolve_battletag_identity(self, player_id: str) -> PlayerIdentity:
        """Resolve a BattleTag to a ``PlayerIdentity`` using search + fallbacks."""
        battletag_input = player_id
        search_json = await fetch_player_summary_json(self.blizzard_client, player_id)
        player_summary = parse_player_summary_json(search_json, player_id)

        if player_summary:
            logger.info("Player Summary retrieved!")
            return PlayerIdentity(
                blizzard_id=player_summary.get("url"),
                player_summary=player_summary,
                battletag_input=battletag_input,
            )

        if search_json:
            identity = await self._try_cached_blizzard_id(
                battletag_input, player_id, search_json
            )
            if identity:
                return identity

        return await self._resolve_via_redirect(player_id, battletag_input, search_json)

    async def _try_cached_blizzard_id(
        self, battletag_input: str, player_id: str, search_json: list
    ) -> PlayerIdentity | None:
        """Check storage for a cached Blizzard ID and retry the search with it."""
        logger.info(
            "Player not found in search — checking persistent storage for cached Blizzard ID"
        )
        cached_blizzard_id = await self.storage.get_player_id_by_battletag(
            battletag_input
        )

        if not cached_blizzard_id:
            return None

        logger.info("Blizzard ID found — retrying to find in search")
        player_summary = parse_player_summary_json(
            search_json, player_id, cached_blizzard_id
        )
        if player_summary:
            return PlayerIdentity(
                blizzard_id=cached_blizzard_id,
                player_summary=player_summary,
                battletag_input=battletag_input,
            )
        return None

    async def _resolve_via_redirect(
        self, player_id: str, battletag_input: str, search_json: list
    ) -> PlayerIdentity:
        """Resolve identity as a last resort via Blizzard redirect HTML fetch."""
        logger.info("No cached mapping — resolving via Blizzard redirect")
        html, blizzard_id, resolved = await self._fetch_career_any_casing(
            player_id, search_json
        )
        if blizzard_id is None:
            # Unknown in every spelling: keep the old flow, which 404s on the
            # page's missing main content.
            return PlayerIdentity(
                blizzard_id=player_id,
                cached_html=html,
                battletag_input=battletag_input,
            )
        # The corrected spelling is what gets stored, so a client that keeps
        # asking with the wrong casing re-resolves on every cold request.
        battletag_input = resolved

        if search_json:
            player_summary = parse_player_summary_json(
                search_json, resolved, blizzard_id
            )
            if player_summary:
                return PlayerIdentity(
                    blizzard_id=blizzard_id,
                    player_summary=player_summary,
                    cached_html=html,
                    battletag_input=battletag_input,
                )

        return PlayerIdentity(
            blizzard_id=blizzard_id,
            cached_html=html,
            battletag_input=battletag_input,
        )

    async def _enrich_from_blizzard_id(
        self, blizzard_id: str
    ) -> tuple[BlizzardSearchPlayer, str | None]:
        """Reverse-enrich: fetch HTML → extract name → search for summary."""
        html, _ = await fetch_player_html(self.blizzard_client, blizzard_id)
        if not html:
            return {}, None

        try:
            player_name = extract_name_from_profile_html(html)
            if player_name:
                logger.debug("Player name {} found, fetching summary...", player_name)
                search_json = await fetch_player_summary_json(
                    self.blizzard_client, player_name
                )
                player_summary = parse_player_summary_json(
                    search_json, player_name, blizzard_id
                )
                if player_summary:
                    return player_summary, html
        except Exception as exc:  # noqa: BLE001
            logger.warning("Reverse enrichment failed: {}", exc)

        return {}, html

    # ------------------------------------------------------------------
    # Unknown player tracking
    # ------------------------------------------------------------------

    def _calculate_retry_after(self, check_count: int) -> int:
        base = settings.unknown_player_initial_retry
        multiplier = settings.unknown_player_retry_multiplier
        max_retry = settings.unknown_player_max_retry
        retry_after = base * (multiplier ** (check_count - 1))
        return min(int(retry_after), max_retry)

    async def _forget_unknown_player(self, *player_ids: str) -> None:
        """Drop the not-found backoff of a player that has just resolved.

        Without this the check count only ever grew: a player who was not
        found once (profile not yet public, a typo, a Blizzard hiccup) got the
        next not-found under a cooldown three times longer, up to the cap,
        even after resolving fine in between.
        """
        if not settings.unknown_players_cache_enabled:
            return
        try:
            for player_id in dict.fromkeys(player_ids):
                await self.cache.delete_player_status(player_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not clear unknown status of {}: {}", player_ids, exc)

    async def _raise_if_cooling_down(self, player_id: str) -> None:
        """404 without asking Blizzard while a not-found cooldown is running.

        nginx answers the single-player routes this way; ``/players/summaries``
        carries its ids in the query string and only reaches this check.
        """
        if not settings.unknown_players_cache_enabled:
            return
        player_status = await self.cache.get_player_status(player_id)
        retry_after = (player_status or {}).get("retry_after", 0)
        if player_status and retry_after > 0:
            raise ParserBlizzardError(
                status_code=HTTPStatus.NOT_FOUND.value,
                message=self._unknown_player_message(
                    retry_after, player_status["check_count"]
                ),
            )

    async def skip_unknown_player_poll(self, player_id: str) -> bool:
        """Whether the four-hourly poll should leave this player out.

        A player Blizzard keeps reporting as unknown (private, mainland China,
        a made-up id) is polled in the first run of the UTC day only, which
        still notices a profile that became public.
        """
        if datetime.now(tz=UTC).hour < _DAILY_POLL_BEFORE_HOUR:
            return False
        player_status = await self.cache.get_player_status(player_id)
        return (
            player_status is not None
            and player_status["check_count"] >= _UNKNOWN_CHECKS_BEFORE_DAILY_POLL
        )

    @staticmethod
    def _unknown_player_message(retry_after: int, check_count: int) -> dict:
        return {
            "error": "Player not found",
            "retry_after": retry_after,
            "next_check_at": int(time.time()) + retry_after,
            "check_count": check_count,
        }

    async def _mark_player_unknown(
        self,
        blizzard_id: str,
        exception: ParserBlizzardError,
        battletag: str | None = None,
    ) -> None:
        if not settings.unknown_players_cache_enabled:
            return
        if exception.status_code != HTTPStatus.NOT_FOUND.value:
            return

        player_status = await self.cache.get_player_status(blizzard_id)
        check_count = player_status["check_count"] + 1 if player_status else 1
        retry_after = self._calculate_retry_after(check_count)

        await self.cache.set_player_status(
            blizzard_id, check_count, retry_after, battletag=battletag
        )

        exception.message = self._unknown_player_message(retry_after, check_count)

        logger.info(
            "Marked player {} as unknown (check #{}, retry in {}s)",
            blizzard_id,
            check_count,
            retry_after,
        )

    async def _handle_player_exceptions(
        self,
        error: Exception,
        player_id: str,
        identity: PlayerIdentity,
    ) -> Never:
        """Translate known parser exceptions to a client-facing error and always raise.

        Raised errors are ``ParserBlizzardError``/``ParserInternalError`` — the API
        layer's registered ``OverfastError`` handler turns them into HTTP responses.
        """
        effective_id = identity.blizzard_id or player_id
        battletag_input = identity.battletag_input
        player_summary = identity.player_summary

        if isinstance(error, ParserBlizzardError):
            # A dict message comes from _raise_if_cooling_down: already counted.
            if error.status_code == HTTPStatus.NOT_FOUND.value and not isinstance(
                error.message, dict
            ):
                await self._mark_player_unknown(
                    effective_id, error, battletag=battletag_input
                )
            raise error

        if isinstance(error, ParserParsingError):
            if "Could not find main content in HTML" in str(error):
                not_found = ParserBlizzardError(
                    status_code=HTTPStatus.NOT_FOUND.value,
                    message="Player not found",
                )
                await self._mark_player_unknown(
                    effective_id, not_found, battletag=battletag_input
                )
                raise not_found from error

            blizzard_url = (
                f"{settings.blizzard_host}{settings.career_path}/"
                f"{player_summary.get('url', effective_id) if player_summary else effective_id}/"
            )
            raise ParserInternalError(blizzard_url, error) from error

        raise error
