"""Immich plugin tests, run against a small in-memory Immich (no network)."""
import json
from urllib.parse import urlsplit

import httpx
import pytest

from verdikt.plugins.immich import ImmichPlugin


class FakeImmich:
    """Mimics the Immich endpoints the plugin uses, for a given major version."""

    def __init__(self, major: int = 3, count: int = 0) -> None:
        self.major = major
        self.assets = [{"id": f"a{i}", "checksum": f"c{i}", "originalFileName": f"{i}.jpg"} for i in range(count)]
        self.requests: list[tuple[str, str, dict]] = []
        self.fail: tuple[int, str] | None = None

    def handle(self, method: str, url: str, **kwargs) -> httpx.Response:
        path = urlsplit(url).path
        body = json.loads(kwargs.get("content") or "{}")
        self.requests.append((method, path, body))
        status, payload = self._route(method, path, body)
        return httpx.Response(status, json=payload, request=httpx.Request(method, url))

    def _route(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        if path.endswith("/thumbnail"):
            return 200, {}
        if self.fail:
            return self.fail[0], {"message": self.fail[1]}
        if path == "/api/albums/album-1":
            album = {"assetCount": len(self.assets)}
            if self.major < 3:
                album["assets"] = self.assets
            return 200, album
        if path in ("/api/search/metadata", "/api/search/smart"):
            start = (body["page"] - 1) * body["size"]
            end = start + body["size"]
            next_page = str(body["page"] + 1) if end < len(self.assets) else None
            return 200, {"assets": {"items": self.assets[start:end], "nextPage": next_page}}
        if path.startswith("/api/assets/"):
            allowed = {2: {"PUT"}, 3: {"PUT", "PATCH"}, 4: {"PATCH"}}[self.major]
            return (200, {}) if method in allowed else (404, {"message": "Cannot " + method})
        return 404, {"message": "Not found"}

    def searches(self) -> list[tuple[str, dict]]:
        return [(p, b) for _, p, b in self.requests if p.startswith("/api/search/")]


@pytest.fixture
def immich(monkeypatch):
    fake = FakeImmich()
    monkeypatch.setattr(httpx, "get", lambda url, **kw: fake.handle("GET", url, **kw))
    monkeypatch.setattr(httpx, "post", lambda url, **kw: fake.handle("POST", url, **kw))
    monkeypatch.setattr(httpx, "request", lambda method, url, **kw: fake.handle(method, url, **kw))
    return fake


def _use(fake: FakeImmich, major: int, count: int) -> None:
    fake.__init__(major, count)


def _plugin(*sources: dict, **config) -> ImmichPlugin:
    return ImmichPlugin({"base_url": "http://immich", "api_key": "k", "sources": list(sources), **config})


def _ingest_all(plugin: ImmichPlugin) -> list[str]:
    paths, state = [], None
    while True:
        items, state = plugin.ingest_batch("p", state)
        paths += [i.source_path for i in items]
        if state is None:
            return paths


def _paths(n: int) -> list[str]:
    return [f"immich://a{i}" for i in range(n)]


ALBUM = {"type": "album", "album_id": "album-1"}


@pytest.mark.parametrize("major", [2, 3, 4])
def test_album_is_ingested_on_every_major_version(immich, major):
    _use(immich, major, 120)
    assert _ingest_all(_plugin(ALBUM)) == _paths(120)
    assert [i.source_path for i in _plugin(ALBUM).fetch("p")] == _paths(120)


@pytest.mark.parametrize("major", [2, 3, 4])
@pytest.mark.parametrize("value", [
    " album-1 ",
    "https://photos.example.com/albums/album-1",
    "https://photos.example.com/albums/album-1/",
    "https://photos.example.com/albums/album-1?at=a1#x",
    "https://photos.example.com/albums/album-1/photos/a1",
    "photos.example.com/immich/albums/album-1",
    "/albums/album-1",
])
def test_album_link_is_accepted(immich, major, value):
    _use(immich, major, 5)
    plugin = _plugin({"type": "album", "album_id": value})
    assert _ingest_all(plugin) == _paths(5)
    assert [i.source_path for i in plugin.fetch("p")] == _paths(5)
    assert plugin.estimate_count() == 5
    assert all(b["albumIds"] == ["album-1"] for _, b in immich.searches())


def test_album_on_v3_filters_search_by_album(immich):
    _use(immich, 3, 5)
    _ingest_all(_plugin(ALBUM))
    path, body = immich.searches()[0]
    assert path == "/api/search/metadata"
    assert body["albumIds"] == ["album-1"]


def test_album_on_v2_does_not_use_search(immich):
    # v2 search is limited to the user's own assets, so shared albums would lose photos.
    _use(immich, 2, 5)
    _ingest_all(_plugin(ALBUM))
    assert immich.searches() == []


def test_empty_album_moves_on_to_next_source(immich):
    _use(immich, 3, 0)
    assert _ingest_all(_plugin(ALBUM, {"type": "all"})) == []
    assert [("albumIds" in b) for _, b in immich.searches()] == [True, False]


def test_search_source_uses_smart_search(immich):
    _use(immich, 3, 5)
    source = {"type": "search", "query": "sunset"}
    _ingest_all(_plugin(source))
    list(_plugin(source).fetch("p"))
    assert [(p, b["query"]) for p, b in immich.searches()] == [("/api/search/smart", "sunset")] * 2


@pytest.mark.parametrize("major", [2, 3])
@pytest.mark.parametrize("source", [ALBUM, {"type": "all"}, {"type": "search", "query": "x"}])
@pytest.mark.parametrize("max_items", [30, 50, 120, 300, 500])
def test_max_items_neither_duplicates_nor_skips(immich, major, source, max_items):
    _use(immich, major, 1000)
    plugin = _plugin({**source, "max_items": max_items})
    assert _ingest_all(plugin) == _paths(max_items)
    assert plugin.get_new_work_ids(set()) == _paths(max_items)


@pytest.mark.parametrize("source, message", [
    ({"type": "album"}, "no album ID"),
    ({"type": "album", "album_id": "https://photos.example.com/share/abc"}, "not an album link or ID"),
    ({"type": "album", "album_id": "https://photos.example.com/photos/a1"}, "not an album link or ID"),
    ({"type": "album", "album_id": "https://photos.example.com/albums"}, "not an album link or ID"),
    ({"type": "album", "album_id": "Summer holidays"}, "not an album link or ID"),
    ({"type": "search", "query": " "}, "no query"),
])
def test_incomplete_source_raises(immich, source, message):
    with pytest.raises(RuntimeError, match=message):
        _plugin(source).ingest_batch("p", None)
    with pytest.raises(RuntimeError, match=message):
        list(_plugin(source).fetch("p"))


def test_api_failure_surfaces_immich_message(immich):
    immich.fail = (403, "Missing required permission: album.read")
    with pytest.raises(RuntimeError, match="HTTP 403: Missing required permission: album.read"):
        _plugin(ALBUM).ingest_batch("p", None)
    with pytest.raises(RuntimeError, match="HTTP 403: Missing required permission: album.read"):
        list(_plugin(ALBUM).fetch("p"))


@pytest.mark.parametrize("major, methods", [
    (2, ["PATCH", "PUT", "PUT"]),  # falls back once, then remembers
    (3, ["PATCH", "PATCH"]),
    (4, ["PATCH", "PATCH"]),
])
def test_update_asset_method_per_version(immich, major, methods):
    _use(immich, major, 0)
    plugin = _plugin()
    plugin._update_asset("a1", {"rating": 4})
    plugin._update_asset("a2", {"rating": 5})
    assert [m for m, _, _ in immich.requests] == methods
    assert immich.requests[-1][2] == {"rating": 5}


def test_update_asset_failure_raises(immich):
    immich.fail = (400, "Not found or no asset.update access")
    with pytest.raises(httpx.HTTPStatusError):
        _plugin()._update_asset("a1", {"rating": 4})
