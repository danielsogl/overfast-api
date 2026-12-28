"""PostgreSQL storage adapter with zstd compression for player profiles"""

from __future__ import annotations

import asyncio
import json
import time
from compression import zstd
from pathlib import Path
from typing import TYPE_CHECKING

import asyncpg

from app.config import settings
from app.domain.parsers import DATA_VERSION
from app.domain.parsers.utils import normalize_player_id
from app.infrastructure.logger import logger
from app.infrastructure.metaclasses import Singleton

if TYPE_CHECKING:
    from datetime import date

    from app.domain.ports.storage import StaticDataCategory

_SCHEMA_SQL = (Path(__file__).parent / "schema.sql").read_text()

# Any fixed bigint, unique to this lock within the database. App, worker and
# scheduler run schema.sql at the same moment on a fresh database, and
# CREATE TYPE / CREATE TABLE IF NOT EXISTS are not safe against each other there:
# the loser fails with a UniqueViolationError on pg_type and its container dies.
_SCHEMA_LOCK_ID = 7_041_872_026


class PostgresStorage(metaclass=Singleton):
    """
    PostgreSQL storage adapter for persistent data.

    Provides persistent storage for:
    - Static data (heroes, maps, gamemodes, roles) as JSONB
    - Player profiles with zstd-compressed HTML

    Uses Singleton pattern to ensure a single connection pool across the application.
    """

    def __init__(self) -> None:
        self._initialized = False
        self._init_lock = asyncio.Lock()

    @staticmethod
    async def _init_connection(conn: asyncpg.Connection) -> None:
        """Register JSON codec so JSONB columns accept/return Python dicts/lists."""
        await conn.set_type_codec(
            "jsonb",
            encoder=json.dumps,
            decoder=json.loads,
            schema="pg_catalog",
        )

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    _MAX_POOL_CREATION_ATTEMPTS = 3

    async def initialize(self) -> None:
        """Create the connection pool and ensure schema exists."""
        async with self._init_lock:
            if self._initialized:
                return

            for attempt in range(1, self._MAX_POOL_CREATION_ATTEMPTS + 1):
                try:
                    self._pool: asyncpg.Pool = await asyncpg.create_pool(
                        dsn=settings.postgres_dsn,
                        min_size=settings.postgres_pool_min_size,
                        max_size=settings.postgres_pool_max_size,
                        # Without this a query that never returns holds its
                        # connection forever. The pool caps at 10, so ten such
                        # queries exhaust it and every later request waits on
                        # acquire() — the API stops answering while postgres
                        # itself looks perfectly healthy to the container check.
                        command_timeout=settings.postgres_command_timeout,
                        init=self._init_connection,
                    )
                    break
                except Exception as exc:
                    if attempt == self._MAX_POOL_CREATION_ATTEMPTS:
                        logger.error("Failed to create PostgreSQL pool: {}", exc)
                        raise
                    logger.warning(
                        "PostgreSQL pool creation attempt {}/{} failed: {}. Retrying in 2s…",
                        attempt,
                        self._MAX_POOL_CREATION_ATTEMPTS,
                        exc,
                    )
                    await asyncio.sleep(2)

            await self._create_schema()
            self._initialized = True
            logger.info("PostgreSQL storage initialized")

    async def _create_schema(self) -> None:
        """Create enum type and tables if they don't exist.

        One process at a time: the transaction-scoped advisory lock queues the
        others, and they find the schema in place when it is their turn.
        """
        async with (
            self._pool.acquire() as conn,  # type: ignore[union-attr]
            conn.transaction(),
        ):
            await conn.execute("SELECT pg_advisory_xact_lock($1)", _SCHEMA_LOCK_ID)
            await conn.execute(_SCHEMA_SQL)

    async def close(self) -> None:
        """Close the connection pool."""
        if self._pool:
            await self._pool.close()
        self._initialized = False

    # ------------------------------------------------------------------ #
    # Compression helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _compress(data: str) -> bytes:
        return zstd.compress(data.encode("utf-8"))

    @staticmethod
    def _decompress(data: bytes) -> str:
        return zstd.decompress(data).decode("utf-8")

    # ------------------------------------------------------------------ #
    # Static data
    # ------------------------------------------------------------------ #

    async def get_static_data(self, key: str) -> dict | None:
        """Get static data by key. Returns dict with 'data' (decompressed str),
        'parsed' (dict/list or None), 'category', 'updated_at' (Unix int),
        'data_version' or None."""
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            row = await conn.fetchrow(
                """SELECT data, parsed, category, updated_at, data_version
                   FROM static_data WHERE key = $1""",
                key,
            )
        if row is None:
            return None

        decompressed_data = self._decompress(row["data"])
        return {
            "data": decompressed_data,
            "parsed": row["parsed"],
            "category": row["category"],
            "updated_at": int(row["updated_at"].timestamp()),
            "data_version": row["data_version"],
        }

    async def set_static_data(
        self,
        key: str,
        data: str,
        category: StaticDataCategory,
        data_version: int = DATA_VERSION,
        parsed: dict | list | None = None,
    ) -> None:
        """Upsert static data. ``data`` is a raw string (HTML or JSON) compressed with zstd.

        ``parsed`` is the parser's output for that same raw string, stored so the
        read path never has to rebuild it. Passing ``None`` writes SQL NULL,
        which the read path reads as "not parsed yet" and handles by parsing
        once — so an omitted argument degrades to the old behaviour rather than
        serving an empty payload.
        """
        compressed = self._compress(data)
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            await conn.execute(
                """INSERT INTO static_data
                       (key, data, parsed, category, data_version, updated_at)
                   VALUES ($1, $2, $3::jsonb, $4::static_data_category, $5, NOW())
                   ON CONFLICT (key) DO UPDATE
                   SET data = EXCLUDED.data,
                       parsed = EXCLUDED.parsed,
                       category = EXCLUDED.category,
                       data_version = EXCLUDED.data_version,
                       updated_at = NOW()""",
                key,
                compressed,
                parsed,
                category.value,
                data_version,
            )

    async def set_static_data_parsed(
        self,
        key: str,
        parsed: dict | list,
        data_version: int = DATA_VERSION,
    ) -> None:
        """Write back a re-parse without touching the raw source or ``updated_at``.

        ``updated_at`` is deliberately left alone. It is what the SWR layer reads
        as the age of the *Blizzard data*, and what nginx turns into the ``Age``
        header. Bumping it here would make a row that was merely re-parsed look
        freshly fetched, suppressing the background refresh that should have run
        and reporting an ``Age`` of 0 for data that may be a day old.
        """
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            await conn.execute(
                """UPDATE static_data
                   SET parsed = $2::jsonb, data_version = $3
                   WHERE key = $1""",
                key,
                parsed,
                data_version,
            )

    # ------------------------------------------------------------------ #
    # Player profiles
    # ------------------------------------------------------------------ #

    async def get_player_profile(self, player_id: str) -> dict | None:
        """Get player profile by player_id.

        Returns dict with 'html', 'parsed' (dict or None), 'summary' (dict),
        'battletag', 'name', 'last_updated_blizzard', 'updated_at' (Unix int),
        'data_version' or None if not found.
        """
        player_id = normalize_player_id(player_id)
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            row = await conn.fetchrow(
                """SELECT battletag, name, html_compressed, parsed, summary,
                          last_updated_blizzard, updated_at, data_version
                   FROM player_profiles WHERE player_id = $1""",
                player_id,
            )
        if row is None:
            return None

        summary = row["summary"] if row["summary"] is not None else {}
        if not summary:
            summary = {"url": player_id, "lastUpdated": row["last_updated_blizzard"]}

        return {
            "html": self._decompress(row["html_compressed"]),
            "parsed": row["parsed"],
            "battletag": row["battletag"],
            "name": row["name"],
            "summary": summary,
            "last_updated_blizzard": row["last_updated_blizzard"],
            "updated_at": int(row["updated_at"].timestamp()),
            "data_version": row["data_version"],
        }

    async def get_player_id_by_battletag(self, battletag: str) -> str | None:
        """Get Blizzard ID (player_id) for a given BattleTag."""
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            row = await conn.fetchrow(
                "SELECT player_id FROM player_profiles WHERE battletag = $1",
                battletag,
            )
        # Normalized on the way out too: rows written before this existed can
        # still hold the encoded spelling, and this id goes straight on to key
        # snapshots and profiles.
        return normalize_player_id(row["player_id"]) if row else None

    async def set_player_profile(
        self,
        player_id: str,
        html: str,
        summary: dict | None = None,
        battletag: str | None = None,
        name: str | None = None,
        last_updated_blizzard: int | None = None,
        data_version: int = DATA_VERSION,
        parsed: dict | None = None,
    ) -> None:
        """Upsert player profile. HTML is zstd-compressed before storage.

        ``parsed`` is the parsed profile for that same HTML. See
        :meth:`set_static_data` for why ``None`` is a safe value to write.
        """
        player_id = normalize_player_id(player_id)
        if summary and last_updated_blizzard is None:
            last_updated_blizzard = summary.get("lastUpdated")

        compressed = self._compress(html)

        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            await conn.execute(
                """INSERT INTO player_profiles
                       (player_id, battletag, name, html_compressed, parsed, summary,
                        last_updated_blizzard, data_version, updated_at)
                   VALUES ($1, $2, $3, $4, $5::jsonb, $6::jsonb, $7, $8, NOW())
                   ON CONFLICT (player_id) DO UPDATE
                   SET battletag = COALESCE(EXCLUDED.battletag, player_profiles.battletag),
                       name = COALESCE(EXCLUDED.name, player_profiles.name),
                       html_compressed = EXCLUDED.html_compressed,
                       parsed = EXCLUDED.parsed,
                       summary = EXCLUDED.summary,
                       last_updated_blizzard = EXCLUDED.last_updated_blizzard,
                       data_version = EXCLUDED.data_version,
                       updated_at = NOW()""",
                player_id,
                battletag,
                name,
                compressed,
                parsed,
                summary,
                last_updated_blizzard,
                data_version,
            )

    async def set_player_profile_parsed(
        self,
        player_id: str,
        parsed: dict,
        data_version: int = DATA_VERSION,
    ) -> None:
        """Write back a re-parse without touching the HTML or ``updated_at``.

        Same reasoning as :meth:`set_static_data_parsed`: ``updated_at`` is the
        age of the Blizzard profile, not of our parse of it.
        """
        player_id = normalize_player_id(player_id)
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            await conn.execute(
                """UPDATE player_profiles
                   SET parsed = $2::jsonb, data_version = $3
                   WHERE player_id = $1""",
                player_id,
                parsed,
                data_version,
            )

    # ------------------------------------------------------------------ #
    # Player snapshots
    # ------------------------------------------------------------------ #

    async def add_player_snapshot(
        self,
        player_id: str,
        last_updated_blizzard: int,
        data: dict,
    ) -> None:
        """Append one snapshot, ignoring a version already recorded."""
        player_id = normalize_player_id(player_id)
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            await conn.execute(
                """INSERT INTO player_snapshots
                       (player_id, last_updated_blizzard, data)
                   VALUES ($1, $2, $3::jsonb)
                   ON CONFLICT (player_id, last_updated_blizzard) DO NOTHING""",
                player_id,
                last_updated_blizzard,
                data,
            )

    async def get_player_snapshots(
        self,
        player_id: str,
        since: int | None = None,
        limit: int = 100,
    ) -> list[dict]:
        """Return a player's snapshots, newest first."""
        player_id = normalize_player_id(player_id)
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            rows = await conn.fetch(
                """SELECT taken_at, last_updated_blizzard, data
                   FROM player_snapshots
                   WHERE player_id = $1
                     AND ($2::double precision IS NULL
                          OR taken_at >= TO_TIMESTAMP($2))
                   ORDER BY taken_at DESC, last_updated_blizzard DESC
                   LIMIT $3""",
                player_id,
                None if since is None else float(since),
                limit,
            )

        return [
            {
                "taken_at": int(row["taken_at"].timestamp()),
                "last_updated_blizzard": row["last_updated_blizzard"],
                "data": row["data"],
            }
            for row in rows
        ]

    # ------------------------------------------------------------------ #
    # Hero stats snapshots
    # ------------------------------------------------------------------ #

    async def add_hero_stats_snapshot(
        self,
        taken_on: date,
        platform: str,
        gamemode: str,
        region: str,
        data: list[dict],
        division: str = "all",
    ) -> None:
        """Record one day's reading, ignoring a day already recorded."""
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            await conn.execute(
                """INSERT INTO hero_stats_snapshots
                       (taken_on, platform, gamemode, region, division, data)
                   VALUES ($1, $2, $3, $4, $5, $6::jsonb)
                   ON CONFLICT (taken_on, platform, gamemode, region, division)
                   DO NOTHING""",
                taken_on,
                platform,
                gamemode,
                region,
                division,
                data,
            )

    async def get_hero_stats_snapshots(
        self,
        platform: str,
        gamemode: str,
        region: str,
        since: int | None = None,
        limit: int = 30,
        division: str = "all",
    ) -> list[dict]:
        """Return recorded hero stats readings, newest first."""
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            rows = await conn.fetch(
                """SELECT taken_on, data
                   FROM hero_stats_snapshots
                   WHERE platform = $1 AND gamemode = $2 AND region = $3
                     AND division = $6
                     AND ($4::double precision IS NULL
                          OR taken_on >= TO_TIMESTAMP($4)::date)
                   ORDER BY taken_on DESC
                   LIMIT $5""",
                platform,
                gamemode,
                region,
                None if since is None else float(since),
                limit,
                division,
            )

        return [{"taken_on": row["taken_on"], "data": row["data"]} for row in rows]

    # ------------------------------------------------------------------ #
    # Maintenance
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    # Push subscriptions
    # ------------------------------------------------------------------ #

    async def upsert_push_subscription(
        self,
        token: str,
        platform: str,
        locale: str,
        player_ids: list[str],
        environment: str = "production",
        recap_player_id: str | None = None,
        timezone: str | None = None,
    ) -> None:
        """Register or refresh one device's rank-alert subscription.

        The app re-sends this on every launch, so the write is an upsert and
        ``updated_at`` doubles as the liveness stamp the pruning job reads.

        The roster is normalized and de-duplicated here rather than trusted as
        sent. A client that holds one player under both Blizzard-ID spellings
        submits both, and the poller then refreshes that player twice and
        sends two identical notifications for one rank move. Order is kept so
        the stored array still reads the way the app composed it.
        """
        player_ids = list(dict.fromkeys(normalize_player_id(p) for p in player_ids))
        if recap_player_id is not None:
            recap_player_id = normalize_player_id(recap_player_id)
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            await conn.execute(
                """INSERT INTO push_subscriptions
                       (token, platform, locale, player_ids, environment,
                        recap_player_id, timezone)
                   VALUES ($1, $2, $3, $4, $5, $6, $7)
                   ON CONFLICT (token) DO UPDATE
                       SET platform        = EXCLUDED.platform,
                           locale          = EXCLUDED.locale,
                           player_ids      = EXCLUDED.player_ids,
                           environment     = EXCLUDED.environment,
                           recap_player_id = EXCLUDED.recap_player_id,
                           timezone        = EXCLUDED.timezone,
                           updated_at      = NOW()""",
                # `last_patch_alert` and `last_recap` are deliberately absent
                # from that SET list: they are ours, not the client's. Adding
                # them would reset on every launch, so opening the app after an
                # alert would earn the same alert again on the next run.
                token,
                platform,
                locale,
                player_ids,
                environment,
                recap_player_id,
                timezone,
            )

    async def delete_push_subscription(self, token: str) -> bool:
        """Drop one device's subscription. True when a row was removed."""
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            result = await conn.execute(
                "DELETE FROM push_subscriptions WHERE token = $1", token
            )
        return int(result.split()[-1]) > 0

    async def get_push_subscribed_player_ids(self) -> list[str]:
        """Every player at least one live device watches, de-duplicated.

        This is the poller's work list: exactly the profiles worth refreshing
        even when nobody has the app open.
        """
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            rows = await conn.fetch(
                """SELECT DISTINCT UNNEST(player_ids) AS player_id
                   FROM push_subscriptions
                   UNION
                   SELECT recap_player_id
                   FROM push_subscriptions
                   WHERE recap_player_id IS NOT NULL"""
            )
        # SQL DISTINCT only collapses identical strings, so rows written before
        # the upsert normalized them can still yield both spellings of one
        # player. De-duplicate again on the normalized form.
        return list(dict.fromkeys(normalize_player_id(r["player_id"]) for r in rows))

    async def get_push_subscriptions_for_player(self, player_id: str) -> list[dict]:
        """Devices watching ``player_id``, as ``{token, platform, locale,
        environment}``.

        Matches either Blizzard-ID spelling. The caller now always asks with
        the normalized one, but a row written before that still stores the
        encoded form, and an exact match would silently find no devices for
        it — a missing notification, which looks like nothing at all. Rows
        heal on the subscribing app's next launch; until then this overlap
        keeps them working.

        ``DISTINCT`` because a row holding both spellings would otherwise
        match twice and notify the device twice.
        """
        player_id = normalize_player_id(player_id)
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            rows = await conn.fetch(
                """SELECT DISTINCT token, platform, locale, environment
                   FROM push_subscriptions
                   WHERE player_ids && ARRAY[$1, $2]::text[]""",
                player_id,
                player_id.replace("|", "%7C"),
            )
        return [dict(row) for row in rows]

    async def get_push_subscriptions(self) -> list[dict]:
        """Every device with its watched players and last announced patch.

        The hero-change poller works per device, not per player: one device
        watching three players who share a main must get one notification, not
        three.
        """
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            rows = await conn.fetch(
                """SELECT token, platform, locale, environment, player_ids,
                          last_patch_alert, recap_player_id, timezone, last_recap
                   FROM push_subscriptions"""
            )
        return [
            {
                **dict(row),
                "player_ids": list(
                    dict.fromkeys(normalize_player_id(p) for p in row["player_ids"])
                ),
            }
            for row in rows
        ]

    async def set_last_recap(self, token: str, recap_date: str) -> None:
        """Record the local date of the recap just sent to this device."""
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            await conn.execute(
                "UPDATE push_subscriptions SET last_recap = $2 WHERE token = $1",
                token,
                recap_date,
            )

    async def set_last_announced_patch(self, token: str, patch_date: str) -> None:
        """Record the patch date just announced to this device."""
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            await conn.execute(
                "UPDATE push_subscriptions SET last_patch_alert = $2 WHERE token = $1",
                token,
                patch_date,
            )

    async def get_last_announced_rank(self, player_id: str) -> str | None:
        """The rank last announced for this player, or None."""
        player_id = normalize_player_id(player_id)
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            row = await conn.fetchrow(
                "SELECT last_announced_rank FROM player_rank_alerts WHERE player_id = $1",
                player_id,
            )
        return row["last_announced_rank"] if row else None

    async def set_last_announced_rank(self, player_id: str, rank: str) -> None:
        """Record the rank just announced for this player."""
        player_id = normalize_player_id(player_id)
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            await conn.execute(
                """INSERT INTO player_rank_alerts
                       (player_id, last_announced_rank, announced_at)
                   VALUES ($1, $2, NOW())
                   ON CONFLICT (player_id) DO UPDATE
                       SET last_announced_rank = EXCLUDED.last_announced_rank,
                           announced_at        = NOW()""",
                player_id,
                rank,
            )

    async def delete_old_push_subscriptions(self, max_age_seconds: int) -> int:
        """Drop subscriptions no launch has refreshed within max_age_seconds.

        A device that uninstalled the app stops re-upserting, so age is the
        only signal that it is gone. FCM also reports unregistered tokens on
        send; this catches the ones that never get sent to.

        Returns:
            Number of deleted rows.
        """
        cutoff = time.time() - max_age_seconds
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            result = await conn.execute(
                "DELETE FROM push_subscriptions WHERE updated_at < TO_TIMESTAMP($1)",
                cutoff,
            )
        deleted = int(result.split()[-1])
        logger.info(
            "Deleted {} stale push subscriptions (max_age={}s)",
            deleted,
            max_age_seconds,
        )
        return deleted

    async def delete_old_player_profiles(self, max_age_seconds: int) -> int:
        """Delete player profiles not updated within max_age_seconds.

        Returns:
            Number of deleted rows.
        """
        cutoff = time.time() - max_age_seconds
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            result = await conn.execute(
                "DELETE FROM player_profiles WHERE updated_at < TO_TIMESTAMP($1)",
                cutoff,
            )
        deleted = int(result.split()[-1])
        logger.info(
            "Deleted {} old player profiles (max_age={}s)", deleted, max_age_seconds
        )
        return deleted

    async def delete_unwatched_rank_alerts(self) -> int:
        """Forget the last rank of players no device watches any more.

        Without this, someone who watches the player again months later would be
        told about a move from that old rank. Returns the number of deleted rows.
        """
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            result = await conn.execute(
                """DELETE FROM player_rank_alerts AS alert
                   WHERE NOT EXISTS (
                       SELECT 1 FROM push_subscriptions
                       WHERE alert.player_id = ANY(player_ids)
                          OR alert.player_id = recap_player_id
                   )"""
            )
        return int(result.split()[-1])

    async def delete_old_player_snapshots(self, max_age_seconds: int) -> int:
        """Delete snapshots taken longer than max_age_seconds ago.

        Returns:
            Number of deleted rows.
        """
        cutoff = time.time() - max_age_seconds
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            result = await conn.execute(
                "DELETE FROM player_snapshots WHERE taken_at < TO_TIMESTAMP($1)",
                cutoff,
            )
        deleted = int(result.split()[-1])
        logger.info(
            "Deleted {} old player snapshots (max_age={}s)", deleted, max_age_seconds
        )
        return deleted

    async def delete_old_hero_stats_snapshots(self, max_age_seconds: int) -> int:
        """Delete hero stats readings taken longer than max_age_seconds ago.

        Returns:
            Number of deleted rows.
        """
        cutoff = time.time() - max_age_seconds
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            result = await conn.execute(
                "DELETE FROM hero_stats_snapshots WHERE taken_on < TO_TIMESTAMP($1)::date",
                cutoff,
            )
        deleted = int(result.split()[-1])
        logger.info(
            "Deleted {} old hero stats snapshots (max_age={}s)",
            deleted,
            max_age_seconds,
        )
        return deleted

    async def clear_all_data(self) -> None:
        """Truncate all tables (for testing)."""
        async with self._pool.acquire() as conn:  # type: ignore[union-attr]
            await conn.execute(
                "TRUNCATE static_data, player_profiles, player_snapshots, "
                "hero_stats_snapshots, push_subscriptions, player_rank_alerts"
            )
