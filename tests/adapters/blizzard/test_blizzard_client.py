"""BlizzardClient: transport failures and the penalty seen by queued callers."""

import asyncio
import time
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import pytest
from fastapi import HTTPException, status

from app.adapters.blizzard.client import BlizzardClient

_THROTTLE_SETTINGS = "app.adapters.blizzard.throttle.settings"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        httpx2.ConnectTimeout("slow"),
        httpx2.ConnectError("dns"),
        httpx2.ReadError("reset"),
        httpx2.RemoteProtocolError("closed"),
    ],
)
async def test_transport_failure_is_a_504(error: Exception):
    client = BlizzardClient()
    client.throttle = None

    with (
        patch.object(client.client, "get", AsyncMock(side_effect=error)),
        pytest.raises(HTTPException) as raised,
    ):
        await client.get("https://example.com")

    assert raised.value.status_code == status.HTTP_504_GATEWAY_TIMEOUT


@pytest.mark.asyncio
async def test_queued_callers_stop_after_a_403():
    client = BlizzardClient()
    assert client.throttle is not None
    get = AsyncMock(return_value=Mock(status_code=status.HTTP_403_FORBIDDEN))
    await client.throttle._cache.set("throttle:last_request", str(time.time()).encode())

    with (
        patch.object(client.client, "get", get),
        patch(f"{_THROTTLE_SETTINGS}.throttle_start_delay", 0.05),
        patch(f"{_THROTTLE_SETTINGS}.throttle_penalty_delay", 0.05),
    ):
        results = await asyncio.gather(
            *(client.get("https://example.com") for _ in range(8)),
            return_exceptions=True,
        )

    assert all(isinstance(result, HTTPException) for result in results)
    get.assert_awaited_once()
