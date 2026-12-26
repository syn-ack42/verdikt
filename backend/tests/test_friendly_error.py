"""Plugin errors shown in the UI must name the source that actually failed."""
import pytest

from verdikt.api.routers.works import _friendly_error, _source_name
from verdikt.plugins.ao3 import AO3Plugin
from verdikt.plugins.immich import ImmichPlugin
from verdikt.plugins.royalroad import RoyalRoadPlugin


@pytest.mark.parametrize("cls, name", [
    (AO3Plugin, "AO3"), (ImmichPlugin, "Immich"), (RoyalRoadPlugin, "Royal Road"),
])
def test_source_name(cls, name):
    assert _source_name(cls) == name


@pytest.mark.parametrize("raw, expected", [
    ("Immich fetch failed: timed out", "did not respond in time"),
    ("[Errno -2] Name or service not known", "Could not find Immich"),
    ("[SSL: CERTIFICATE_VERIFY_FAILED]", "Secure connection to Immich failed"),
    ("[Errno 111] Connection refused", "Could not connect to Immich"),
    ("HTTP 429: slow down", "rate-limited"),
    ("HTTP 403: nope", "refused the request"),
])
def test_network_errors_name_the_source(raw, expected):
    message = _friendly_error(RuntimeError(raw), "Immich")
    assert expected in message
    assert "Immich" in message
    assert "AO3" not in message


def test_403_keeps_the_cause():
    exc = RuntimeError("Immich fetch failed: HTTP 403: Missing required permission: album.read")
    assert "Missing required permission: album.read" in _friendly_error(exc, "Immich")


@pytest.mark.parametrize("raw", [
    "HTTP 500 for /api/albums/3f1c0b7e-429a-4d21-8403-0a4290403bb1",
    "HTTP 500 for /api/albums/3f1c0b7e-1111-4403-8429-0a4290403bb1",
])
def test_status_digits_inside_ids_are_ignored(raw):
    assert _friendly_error(RuntimeError(raw), "Immich") == f"Unexpected error: {raw}"
