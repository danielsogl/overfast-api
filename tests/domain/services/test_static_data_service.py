"""Tests for StaticDataService — get_or_fetch, _parse_stored, _store_in_storage"""

import asyncio
import time
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.domain.exceptions import ParserParsingError
from app.domain.parsers import DATA_VERSION
from app.domain.services.static_data_service import StaticDataService, StaticFetchConfig


def _make_service() -> StaticDataService:
    cache = AsyncMock()
    storage = AsyncMock()
    blizzard_client = AsyncMock()
    task_queue = AsyncMock()
    return StaticDataService(cache, storage, blizzard_client, task_queue)


def _make_config(
    *,
    fetcher=None,
    parser=None,
    result_filter=None,
    storage_key="heroes:en-us",
    cache_key="/heroes",
    entity_type="heroes",
    staleness_threshold=3600,
) -> StaticFetchConfig:
    if fetcher is None:
        fetcher = lambda: [{"key": "ana"}]  # noqa: E731
    return StaticFetchConfig(
        storage_key=storage_key,
        fetcher=fetcher,
        parser=parser,
        cache_key=cache_key,
        cache_ttl=86400,
        staleness_threshold=staleness_threshold,
        entity_type=entity_type,
        result_filter=result_filter,
    )


class TestGetOrFetch:
    @pytest.mark.asyncio
    async def test_cold_fetch_when_storage_miss(self):
        """When storage returns None, performs a cold fetch."""
        svc = _make_service()
        cast("Any", svc.storage).get_static_data.return_value = None

        parsed = [{"key": "ana"}]
        config = _make_config(fetcher=lambda: parsed)

        data, is_stale, age = await svc.get_or_fetch(config)

        assert data == parsed
        assert is_stale is False
        assert age == 0

    @pytest.mark.asyncio
    async def test_serves_fresh_from_storage(self):
        """Storage hit with fresh data returns is_stale=False."""
        svc = _make_service()
        now = int(time.time())
        cast("Any", svc.storage).get_static_data.return_value = {
            "data": "raw-html",
            "data_version": DATA_VERSION,
            "updated_at": now - 100,  # 100s old, threshold=3600 → fresh
        }

        parsed = [{"key": "ana"}]
        config = _make_config(
            fetcher=lambda: parsed,
            parser=lambda _html: parsed,
            staleness_threshold=3600,
        )

        _data, is_stale, age = await svc.get_or_fetch(config)

        assert is_stale is False
        assert 99 <= age <= 102  # noqa: PLR2004

        # Age header correctness: stored_at must be the original updated_at (not now)
        # so that nginx/Lua computes Age from the true data age, not the Valkey write time.
        call_kwargs = cast("Any", svc.cache).update_api_cache.call_args.kwargs
        assert call_kwargs["stored_at"] == now - 100

    @pytest.mark.asyncio
    async def test_serves_stale_from_storage_and_enqueues_refresh(self):
        """Storage hit with stale data returns is_stale=True and enqueues refresh."""
        svc = _make_service()
        now = int(time.time())
        updated_at = now - 7200  # 7200s old, threshold=3600 → stale
        cast("Any", svc.storage).get_static_data.return_value = {
            "data": "old-html",
            "data_version": DATA_VERSION,
            "updated_at": updated_at,
        }

        parsed = [{"key": "ana"}]
        config = _make_config(
            fetcher=lambda: parsed,
            parser=lambda _html: parsed,
            staleness_threshold=3600,
        )

        _data, is_stale, age = await svc.get_or_fetch(config)

        assert is_stale is True
        assert age >= 3600  # noqa: PLR2004
        cast("Any", svc.task_queue).enqueue.assert_awaited_once()

        # Age header correctness: stored_at must be the original updated_at (not now),
        # and cache_ttl must be the full config.cache_ttl (not stale_cache_timeout).
        call_kwargs = cast("Any", svc.cache).update_api_cache.call_args.kwargs
        assert call_kwargs["stored_at"] == updated_at
        assert (
            cast("Any", svc.cache).update_api_cache.call_args.args[2]
            == config.cache_ttl
        )

    @pytest.mark.asyncio
    async def test_result_filter_applied(self):
        """result_filter is called on the data before returning."""
        svc = _make_service()
        cast("Any", svc.storage).get_static_data.return_value = None

        all_heroes = [{"key": "ana"}, {"key": "mercy"}]
        filtered = [{"key": "ana"}]

        config = _make_config(
            fetcher=lambda: all_heroes,
            result_filter=lambda heroes: [h for h in heroes if h["key"] == "ana"],
        )

        data, _, _ = await svc.get_or_fetch(config)

        assert data == filtered


class TestParseStored:
    @pytest.mark.asyncio
    async def test_uses_parser_when_set(self):
        """With parser, _parse_stored calls parser(raw) and returns result."""
        svc = _make_service()
        parser = MagicMock(return_value=[{"key": "ana"}])
        config = _make_config(parser=parser)

        result = await svc._parse_stored("raw-html", config)

        parser.assert_called_once_with("raw-html")
        assert result == [{"key": "ana"}]

    @pytest.mark.asyncio
    async def test_calls_sync_fetcher_when_no_parser(self):
        """Without parser (CSV source), _parse_stored re-calls the sync fetcher."""
        svc = _make_service()
        sync_fetcher = MagicMock(return_value=[{"key": "map-a"}])
        config = _make_config(fetcher=sync_fetcher, parser=None)

        result = await svc._parse_stored("stored-json", config)

        sync_fetcher.assert_called_once()
        assert result == [{"key": "map-a"}]

    @pytest.mark.asyncio
    async def test_calls_async_fetcher_when_no_parser(self):
        """Without parser (CSV source), _parse_stored awaits async fetcher."""
        svc = _make_service()

        async def async_fetcher():
            return [{"key": "gamemode-a"}]

        config = _make_config(fetcher=async_fetcher, parser=None)
        result = await svc._parse_stored("stored-json", config)

        assert result == [{"key": "gamemode-a"}]


class TestStoreInStorage:
    @pytest.mark.asyncio
    async def test_stores_successfully(self):
        """_store_in_storage calls storage.set_static_data."""
        svc = _make_service()
        await svc._store_in_storage("heroes:en-us", "<html>", "heroes")

        cast("Any", svc.storage).set_static_data.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_exception_is_swallowed(self):
        """Storage write errors are logged and swallowed."""
        svc = _make_service()
        cast("Any", svc.storage).set_static_data.side_effect = Exception("disk full")
        # Should not raise
        await svc._store_in_storage("heroes:en-us", "<html>", "heroes")


class TestParsedWriteThrough:
    @pytest.mark.asyncio
    async def test_fresh_fetch_stores_parsed_payload(self):
        """A cold fetch stores both raw and parsed, stamped with DATA_VERSION."""
        svc = _make_service()
        cast("Any", svc.storage).get_static_data.return_value = None

        parsed = [{"key": "ana"}]
        config = _make_config(fetcher=lambda: "<html>", parser=lambda _html: parsed)

        await svc.get_or_fetch(config)

        call_kwargs = cast("Any", svc.storage).set_static_data.call_args.kwargs
        assert call_kwargs["parsed"] == parsed
        assert call_kwargs["data_version"] == DATA_VERSION

    @pytest.mark.asyncio
    async def test_storage_hit_with_current_version_skips_parser(self):
        """A storage hit whose data_version matches DATA_VERSION uses stored parsed as-is."""
        svc = _make_service()
        now = int(time.time())
        cast("Any", svc.storage).get_static_data.return_value = {
            "data": "raw-html",
            "parsed": [{"key": "ana"}],
            "data_version": DATA_VERSION,
            "updated_at": now - 100,
        }

        parser = MagicMock(side_effect=AssertionError("parser must not be called"))
        config = _make_config(fetcher=lambda: "<html>", parser=parser)

        data, _is_stale, _age = await svc.get_or_fetch(config)

        parser.assert_not_called()
        assert data == [{"key": "ana"}]
        cast("Any", svc.storage).set_static_data_parsed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_storage_hit_with_stale_version_refetches_from_source(self):
        """Data pushed with a new DATA_VERSION (a hero added to heroes.csv) must
        not be merged into Blizzard's page from before it: the source is fetched
        again instead of the stored page being re-parsed."""
        svc = _make_service()
        cast("Any", svc.storage).get_static_data.return_value = {
            "data": "html-without-the-new-hero",
            "parsed": [{"key": "ana"}],
            "data_version": DATA_VERSION - 1,
            "updated_at": int(time.time()) - 100,
        }

        def parser(raw: str) -> list[dict[str, str]]:
            return [{"key": "ana"}, {"key": "hudson"}] if raw == "live-html" else []

        config = _make_config(fetcher=lambda: "live-html", parser=parser)

        data, is_stale, age = await svc.get_or_fetch(config)

        assert (data, is_stale, age) == ([{"key": "ana"}, {"key": "hudson"}], False, 0)
        stored_kwargs = cast("Any", svc.storage).set_static_data.call_args.kwargs
        assert stored_kwargs["data"] == "live-html"

    @pytest.mark.asyncio
    async def test_stale_version_falls_back_to_stored_source_when_refetch_fails(
        self,
    ):
        """Blizzard being down must not turn a version bump into an outage."""
        svc = _make_service()
        cast("Any", svc.storage).get_static_data.return_value = {
            "data": "raw-html",
            "parsed": [{"key": "old"}],
            "data_version": DATA_VERSION - 1,
            "updated_at": int(time.time()) - 100,
        }

        def fetcher() -> str:
            msg = "Blizzard unavailable"
            raise RuntimeError(msg)

        parsed = [{"key": "ana"}]
        config = _make_config(fetcher=fetcher, parser=lambda _html: parsed)

        data, _is_stale, _age = await svc.get_or_fetch(config)

        assert data == parsed
        write_back_kwargs = cast(
            "Any", svc.storage
        ).set_static_data_parsed.call_args.kwargs
        assert write_back_kwargs["data_version"] == DATA_VERSION

    @pytest.mark.asyncio
    async def test_storage_hit_with_missing_parsed_parses_and_writes_back(self):
        """A storage hit with parsed=None (pre-existing row) parses raw and writes back."""
        svc = _make_service()
        now = int(time.time())
        cast("Any", svc.storage).get_static_data.return_value = {
            "data": "raw-html",
            "parsed": None,
            "data_version": DATA_VERSION,
            "updated_at": now - 100,
        }

        parsed = [{"key": "ana"}]
        parser = MagicMock(return_value=parsed)
        config = _make_config(fetcher=lambda: "<html>", parser=parser)

        data, _is_stale, _age = await svc.get_or_fetch(config)

        parser.assert_called_once_with("raw-html")
        assert data == parsed
        cast("Any", svc.storage).set_static_data_parsed.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_stored_raw_that_no_longer_parses_is_refetched(self):
        """Old raw from a previous Blizzard layout must not 500 forever."""
        svc = _make_service()
        cast("Any", svc.storage).get_static_data.return_value = {
            "data": "old-layout-html",
            "parsed": None,
            "data_version": DATA_VERSION - 1,
            "updated_at": int(time.time()) - 100,
        }

        parsed = [{"key": "ana"}]

        def parser(raw: str) -> list[dict[str, str]]:
            if raw == "old-layout-html":
                msg = "list index out of range"
                raise ParserParsingError(msg)
            return parsed

        config = _make_config(fetcher=lambda: "live-html", parser=parser)

        data, is_stale, age = await svc.get_or_fetch(config)

        assert (data, is_stale, age) == (parsed, False, 0)
        stored_kwargs = cast("Any", svc.storage).set_static_data.call_args.kwargs
        assert stored_kwargs["data"] == "live-html"

    @pytest.mark.asyncio
    async def test_write_back_does_not_change_reported_age(self):
        """A lazy re-parse write-back does not affect the age/staleness computed from updated_at."""
        svc = _make_service()
        now = int(time.time())
        updated_at = now - 100
        cast("Any", svc.storage).get_static_data.return_value = {
            "data": "raw-html",
            "parsed": None,
            "data_version": DATA_VERSION,
            "updated_at": updated_at,
        }

        config = _make_config(
            fetcher=lambda: "<html>",
            parser=lambda _html: [{"key": "ana"}],
            staleness_threshold=3600,
        )

        _data, is_stale, age = await svc.get_or_fetch(config)

        assert is_stale is False
        assert 99 <= age <= 102  # noqa: PLR2004
        call_kwargs = cast("Any", svc.cache).update_api_cache.call_args.kwargs
        assert call_kwargs["stored_at"] == updated_at

    @pytest.mark.asyncio
    async def test_csv_source_never_reads_or_writes_parsed(self):
        """CSV sources (no parser) always re-read the local file and never touch stored parsed."""
        svc = _make_service()
        now = int(time.time())
        cast("Any", svc.storage).get_static_data.return_value = {
            "data": '[{"key": "old"}]',
            "parsed": [{"key": "should-not-be-used"}],
            "data_version": DATA_VERSION,
            "updated_at": now - 100,
        }

        fresh = [{"key": "map-a"}]
        fetcher = MagicMock(return_value=fresh)
        config = _make_config(fetcher=fetcher, parser=None)

        data, _is_stale, _age = await svc.get_or_fetch(config)

        fetcher.assert_called_once()
        assert data == fresh
        cast("Any", svc.storage).set_static_data_parsed.assert_not_awaited()


class TestSharedFetch:
    """Concurrent misses for one storage key cost one source fetch."""

    @pytest.mark.asyncio
    async def test_concurrent_misses_share_one_fetch_and_keep_their_filter(self):
        svc = _make_service()
        cast("Any", svc.storage).get_static_data.return_value = None
        calls = 0

        async def fetch() -> list[int]:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.01)
            return [1, 2, 3]

        results = await asyncio.gather(
            svc.get_or_fetch(_make_config(fetcher=fetch)),
            svc.get_or_fetch(
                _make_config(fetcher=fetch, result_filter=lambda data: data[:1])
            ),
        )

        assert calls == 1
        assert [result.data for result in results] == [[1, 2, 3], [1]]

    @pytest.mark.asyncio
    async def test_failure_is_shared_and_not_remembered(self):
        svc = _make_service()
        cast("Any", svc.storage).get_static_data.return_value = None
        fetch = AsyncMock(side_effect=[RuntimeError("down"), [1]])

        async def fetcher() -> list[int]:
            await asyncio.sleep(0)
            return await fetch()

        config = _make_config(fetcher=fetcher)
        results = await asyncio.gather(
            *(svc.get_or_fetch(config) for _ in range(3)), return_exceptions=True
        )

        assert all(isinstance(result, RuntimeError) for result in results)
        assert (await svc.get_or_fetch(config)).data == [1]
