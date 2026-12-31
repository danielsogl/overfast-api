"""Tests for the APNs and FCM senders.

Both sign a real JWT against a throwaway key generated per session, so the
signing path is exercised rather than mocked; only the network is faked.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import httpx2
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.adapters.push.senders import ApnsSender, FcmSender, PushSender
from app.adapters.push.token_source import ApnsTokenSource
from app.domain.enums import PushEnvironment
from app.domain.ports.push_sender import PushMessage

if TYPE_CHECKING:
    from pathlib import Path

IOS = PushMessage(
    token="apns-token-aaaaaaaa",
    platform="ios",
    title="Rank Update",
    body="X is now Diamond 2",
    player_id="Foo-1234",
)
ANDROID = PushMessage(
    token="fcm-token-bbbbbbbb",
    platform="android",
    title="Rank Update",
    body="X is now Gold 1",
    player_id="Foo-1234",
)
IOS_HERO = PushMessage(
    token="apns-token-cccccccc",
    platform="ios",
    title="Hero Update",
    body="Changes to D.Va in the latest patch",
    hero_key="dva",
)
ANDROID_HERO = PushMessage(
    token="fcm-token-dddddddd",
    platform="android",
    title="Hero Update",
    body="Changes to D.Va in the latest patch",
    hero_key="dva",
)


@pytest.fixture(scope="session")
def apns_key_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    key = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path_factory.mktemp("push") / "apns.p8"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return path


@pytest.fixture(scope="session")
def service_account_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = tmp_path_factory.mktemp("push") / "service-account.json"
    path.write_text(
        json.dumps(
            {
                "client_email": "sender@example.iam.gserviceaccount.com",
                "token_uri": "https://oauth2.googleapis.com/token",
                "private_key": key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                ).decode(),
            }
        )
    )
    return path


def _apns(key_path: Path, environment: str = PushEnvironment.PRODUCTION.value):
    """An ApnsSender holding one real signing key for `environment`."""
    return ApnsSender(
        {environment: ApnsTokenSource(str(key_path), "ABC1234567", "9G42264X4W")}
    )


def _transport(handler) -> httpx2.MockTransport:
    return httpx2.MockTransport(handler)


def _patch_client(monkeypatch: pytest.MonkeyPatch, handler) -> list[httpx2.Request]:
    """Route every AsyncClient through a mock transport, recording requests."""
    seen: list[httpx2.Request] = []

    def recording(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    original = httpx2.AsyncClient.__init__

    def patched(self, *args, **kwargs):
        kwargs["transport"] = _transport(recording)
        kwargs.pop("http2", None)
        original(self, *args, **kwargs)

    monkeypatch.setattr(httpx2.AsyncClient, "__init__", patched)
    return seen


class TestApnsSender:
    @pytest.mark.asyncio
    async def test_sends_the_alert_and_keeps_the_token(
        self, apns_key_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        seen = _patch_client(
            monkeypatch, lambda _: httpx2.Response(httpx2.codes.OK, json={})
        )

        gone = await _apns(apns_key_path).send([IOS])

        assert gone == []
        request = seen[0]
        assert request.url.path.endswith(f"/3/device/{IOS.token}")
        assert request.headers["apns-topic"] == "com.mytech.OverwatchStats"
        assert request.headers["authorization"].startswith("bearer ey")
        payload = json.loads(request.content)
        assert payload["aps"]["alert"] == {"title": IOS.title, "body": IOS.body}
        # Beside `aps`, not inside it: APNs passes every other top-level key
        # through to the app, and anything added under `aps` would instead be
        # interpreted as a system field.
        assert payload["player_id"] == IOS.player_id
        assert "hero_key" not in payload

    @pytest.mark.asyncio
    async def test_a_hero_alert_carries_no_player_id(
        self, apns_key_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """A null would read as a destination; the key is omitted instead."""
        seen = _patch_client(
            monkeypatch, lambda _: httpx2.Response(httpx2.codes.OK, json={})
        )

        await _apns(apns_key_path).send([IOS_HERO])

        payload = json.loads(seen[0].content)
        assert payload["hero_key"] == "dva"
        assert "player_id" not in payload

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reason", ["Unregistered", "BadDeviceToken"])
    async def test_reports_a_dead_token(
        self, apns_key_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
    ):
        _patch_client(
            monkeypatch,
            lambda _: httpx2.Response(httpx2.codes.GONE, json={"reason": reason}),
        )

        gone = await _apns(apns_key_path).send([IOS])

        assert gone == [IOS.token]

    @pytest.mark.asyncio
    async def test_keeps_the_token_when_the_topic_does_not_match(
        self, apns_key_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """A mistyped bundle id returns this for every device at once."""
        _patch_client(
            monkeypatch,
            lambda _: httpx2.Response(
                httpx2.codes.BAD_REQUEST, json={"reason": "DeviceTokenNotForTopic"}
            ),
        )

        gone = await _apns(apns_key_path).send([IOS])

        assert gone == []

    @pytest.mark.asyncio
    async def test_keeps_the_token_on_a_transient_failure(
        self, apns_key_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """A 503 says nothing about the device, so the row must survive."""
        _patch_client(
            monkeypatch,
            lambda _: httpx2.Response(
                httpx2.codes.SERVICE_UNAVAILABLE, json={"reason": "ServiceUnavailable"}
            ),
        )

        gone = await _apns(apns_key_path).send([IOS])

        assert gone == []

    @pytest.mark.asyncio
    async def test_signs_the_provider_token_once_for_many_devices(
        self, apns_key_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        seen = _patch_client(
            monkeypatch, lambda _: httpx2.Response(httpx2.codes.OK, json={})
        )
        messages = [
            PushMessage(
                token=f"token-{i:08d}",
                platform="ios",
                title="T",
                body="B",
                player_id="Foo-1234",
            )
            for i in range(3)
        ]

        await _apns(apns_key_path).send(messages)

        assert len({r.headers["authorization"] for r in seen}) == 1

    @pytest.mark.asyncio
    async def test_keeps_a_token_whose_environment_has_no_key(
        self, apns_key_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """A sandbox build on a production-only deployment is not a dead device."""

        def handler(_: httpx2.Request) -> httpx2.Response:
            pytest.fail("must not send without a key for the environment")

        _patch_client(monkeypatch, handler)
        sandbox = PushMessage(
            token="apns-token-cccccccc",
            platform="ios",
            title="T",
            body="B",
            player_id="Foo-1234",
            environment=PushEnvironment.SANDBOX.value,
        )

        gone = await _apns(apns_key_path).send([sandbox])

        assert gone == []

    @pytest.mark.asyncio
    async def test_picks_the_host_matching_the_token_environment(
        self, apns_key_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        seen = _patch_client(
            monkeypatch, lambda _: httpx2.Response(httpx2.codes.OK, json={})
        )
        sandbox = PushMessage(
            token="apns-token-cccccccc",
            platform="ios",
            title="T",
            body="B",
            player_id="Foo-1234",
            environment=PushEnvironment.SANDBOX.value,
        )

        await _apns(apns_key_path, PushEnvironment.SANDBOX.value).send([sandbox])

        assert seen[0].url.host == "api.sandbox.push.apple.com"


class TestFcmSender:
    @staticmethod
    def _handler(send_response: httpx2.Response):
        def handler(request: httpx2.Request) -> httpx2.Response:
            if "oauth2" in str(request.url):
                return httpx2.Response(
                    httpx2.codes.OK, json={"access_token": "ya29.test"}
                )
            return send_response

        return handler

    @pytest.mark.asyncio
    async def test_exchanges_the_assertion_then_sends(
        self, service_account_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        seen = _patch_client(
            monkeypatch, self._handler(httpx2.Response(httpx2.codes.OK, json={}))
        )

        gone = await FcmSender(str(service_account_path), "proj").send([ANDROID])

        assert gone == []
        token_request, send_request = seen
        assert "oauth2" in str(token_request.url)
        assert send_request.headers["authorization"] == "Bearer ya29.test"
        message = json.loads(send_request.content)["message"]
        assert message["token"] == ANDROID.token
        # FCM `data` values must be strings, and this is what the tap handler
        # reads to open the right profile.
        assert message["data"] == {"player_id": ANDROID.player_id}

    @pytest.mark.asyncio
    async def test_a_hero_alert_sends_a_string_only_data_block(
        self, service_account_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """FCM rejects a non-string `data` value, so an unset key is omitted."""
        seen = _patch_client(
            monkeypatch, self._handler(httpx2.Response(httpx2.codes.OK, json={}))
        )

        await FcmSender(str(service_account_path), "proj").send([ANDROID_HERO])

        message = json.loads(seen[1].content)["message"]
        assert message["data"] == {"hero_key": "dva"}
        assert all(isinstance(value, str) for value in message["data"].values())

    @pytest.mark.asyncio
    async def test_keeps_the_token_on_invalid_argument(
        self, service_account_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """FCM returns this for a bad payload too, and cannot tell us which.

        Dropping on it would let one malformed message shape delete every
        subscription in a single poll.
        """
        _patch_client(
            monkeypatch,
            self._handler(
                httpx2.Response(
                    httpx2.codes.BAD_REQUEST,
                    json={"error": {"status": "INVALID_ARGUMENT"}},
                )
            ),
        )

        gone = await FcmSender(str(service_account_path), "proj").send([ANDROID])

        assert gone == []

    @pytest.mark.asyncio
    async def test_reports_an_unregistered_token(
        self, service_account_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        _patch_client(
            monkeypatch,
            self._handler(
                httpx2.Response(
                    httpx2.codes.NOT_FOUND, json={"error": {"status": "UNREGISTERED"}}
                )
            ),
        )

        gone = await FcmSender(str(service_account_path), "proj").send([ANDROID])

        assert gone == [ANDROID.token]

    @pytest.mark.asyncio
    async def test_sends_nothing_when_the_token_exchange_fails(
        self, service_account_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        def handler(request: httpx2.Request) -> httpx2.Response:
            if "oauth2" in str(request.url):
                return httpx2.Response(httpx2.codes.UNAUTHORIZED, text="nope")
            pytest.fail("must not send without a token")

        _patch_client(monkeypatch, handler)

        gone = await FcmSender(str(service_account_path), "proj").send([ANDROID])

        assert gone == []

    @pytest.mark.asyncio
    async def test_an_unreachable_token_endpoint_does_not_raise(
        self, service_account_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Raising would end the poll for every player still to be checked."""

        def handler(_: httpx2.Request) -> httpx2.Response:
            msg = "timed out"
            raise httpx2.ConnectTimeout(msg)

        _patch_client(monkeypatch, handler)

        gone = await FcmSender(str(service_account_path), "proj").send([ANDROID])

        assert gone == []


class TestPushSender:
    @pytest.mark.asyncio
    async def test_routes_each_message_to_its_own_service(self):
        class Fake:
            def __init__(self) -> None:
                self.seen: list[PushMessage] = []

            async def send(self, messages) -> list[str]:
                self.seen.extend(messages)
                return []

        apns, fcm = Fake(), Fake()

        await PushSender(apns, fcm).send([IOS, ANDROID])

        assert apns.seen == [IOS]
        assert fcm.seen == [ANDROID]

    @pytest.mark.asyncio
    async def test_delivers_android_while_apple_is_unconfigured(self):
        """Half-configured is normal while one key is still being provisioned."""

        class Fake:
            async def send(self, messages) -> list[str]:
                return [m.token for m in messages]

        gone = await PushSender(None, Fake()).send([IOS, ANDROID])

        assert gone == [ANDROID.token]

    @pytest.mark.asyncio
    async def test_ignores_a_message_for_an_unknown_platform(self):
        gone = await PushSender(None, None).send(
            [
                PushMessage(
                    token="t-12345678",
                    platform="windows",
                    title="T",
                    body="B",
                    player_id="Foo-1234",
                )
            ]
        )

        assert gone == []
