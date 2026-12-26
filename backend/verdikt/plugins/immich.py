"""Immich plugin — fetch photos from a self-hosted Immich instance.

Supports three source types:
  album   — all assets in a specific album (by album link or UUID)
  search  — photos matching a natural-language query (Immich smart search)
  all     — all photos in the library (paginated)

Storage modes (thumbnail_size config key):
  preview   (default) — ~200 KB JPEG at 1280 px; fetched once during pipeline chunk phase
  thumbnail — ~30 KB JPEG at 250 px; fetched once
  none      — content never stored; fetched from Immich on every access

Writeback:
  Writes weighted-average Verdikt ratings as Immich star ratings (1–5).
  Writes LLM-generated chunk descriptions back to the Immich asset description,
  prefixed with "#verdikt:" for idempotent re-writeback.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar

import httpx

from verdikt.core.models import ContentType, Domain, MaterialItem
from verdikt.plugins.base import PluginBase

log = logging.getLogger(__name__)

_DEFAULT_MAX_ITEMS = 500
_PAGE_SIZE = 250
_BATCH_SIZE = 50  # items per batched-ingest page


class ImmichPlugin(PluginBase):
    plugin_name = "immich"
    supported_domains: ClassVar[frozenset[Domain]] = frozenset({Domain.IMAGE})

    def __init__(self, config: dict) -> None:
        self._base_url = config.get("base_url", "").rstrip("/")
        self._api_key = config.get("api_key", "")
        self._thumbnail_size = config.get("thumbnail_size", "preview")
        self._sources: list[dict] = config.get("sources") or [{"type": "all", "max_items": _DEFAULT_MAX_ITEMS}]
        self._batch_size: int = int(config.get("batch_size") or _BATCH_SIZE)
        self._update_method = "PATCH"  # downgraded to PUT for servers without PATCH

    # ── PluginBase protocol ────────────────────────────────────────────────────

    @classmethod
    def config_schema(cls) -> dict:
        return {
            "title": "Immich",
            "description": "Fetch photos from a self-hosted Immich instance",
            "type": "object",
            "properties": {
                "base_url": {
                    "type": "string",
                    "format": "uri",
                    "title": "Immich URL",
                    "description": "e.g. http://192.168.1.10:2283",
                },
                "api_key": {
                    "type": "string",
                    "format": "password",
                    "title": "API Key",
                    "description": "Create one in Immich › Account Settings › API Keys",
                },
                "thumbnail_size": {
                    "type": "string",
                    "enum": ["preview", "thumbnail", "none"],
                    "title": "Image storage",
                    "default": "preview",
                    "description": (
                        "preview (~200 KB, default) — store once at ingest; "
                        "thumbnail (~30 KB) — store once, smaller; "
                        "none — never store, fetch from Immich on every access (Immich must always be reachable)"
                    ),
                },
                "sources": {
                    "type": "array",
                    "title": "Sources",
                    "default": [{"type": "all", "max_items": 500}],
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {
                                "type": "string",
                                "enum": ["album", "search", "all"],
                                "title": "Type",
                                "description": "album — one specific album  ·  search — photos matching a query  ·  all — entire library",
                            },
                            "album_id": {
                                "type": "string",
                                "title": "Album link or ID",
                                "description": "Paste the album's address from Immich, or just its ID (for type=album)",
                            },
                            "query": {
                                "type": "string",
                                "title": "Search query",
                                "description": "Describe what to find, e.g. sunset at the beach (for type=search)",
                            },
                            "max_items": {
                                "type": "integer",
                                "title": "Max items",
                                "default": 500,
                                "minimum": 1,
                                "maximum": 5000,
                            },
                        },
                        "required": ["type"],
                    },
                },
                "batch_size": {
                    "type": "integer",
                    "title": "Batch size",
                    "default": 50,
                    "minimum": 10,
                    "maximum": 250,
                    "description": (
                        "Photos fetched and processed per batch "
                        "(lower = faster first results; higher = fewer pipeline runs)"
                    ),
                },
            },
            "required": ["base_url", "api_key"],
        }

    @classmethod
    def help_markdown(cls) -> str:
        here = Path(__file__).with_name("immich_help.md")
        return here.read_text(encoding="utf-8") if here.exists() else ""

    @classmethod
    def supports_remote_content(cls) -> bool:
        return True

    @classmethod
    def plugin_actions(cls) -> list[dict]:
        return [{
            "name": "writeback",
            "title": "Write back to Immich",
            "description": "Push Verdikt ratings and AI descriptions back to Immich assets.",
            "options_schema": {
                "type": "object",
                "properties": {
                    "write_ratings": {
                        "type": "boolean",
                        "title": "Write ratings as Immich star ratings (1–5)",
                        "default": True,
                    },
                    "write_descriptions": {
                        "type": "boolean",
                        "title": "Write AI-generated descriptions (prefixed #verdikt:)",
                        "default": True,
                    },
                },
            },
        }]

    def run_action(self, action_name: str, project_id: str, session: object, options: dict) -> dict:
        if action_name == "writeback":
            return self.writeback(project_id, session, options)
        raise NotImplementedError(action_name)

    # ── Batched ingest protocol ────────────────────────────────────────────────

    @classmethod
    def supports_batched_ingest(cls) -> bool:
        return True

    def ingest_batch(
        self,
        project_id: str,
        state: dict | None,
        existing_hashes: dict[str, str] | None = None,
    ) -> tuple[list[MaterialItem], dict | None]:
        """Fetch one page of Immich assets.

        State shape: {"source_index": int, "page": int}
        existing_hashes: {source_path: content_hash} — assets whose hash matches are returned
            with skip_content=True (no thumbnail download) so the router marks them unchanged.
        Returns (items, next_state). next_state is None when all sources are exhausted.
        """
        if state is None:
            state = {"source_index": 0, "page": 1}

        source_index: int = state.get("source_index", 0)
        page: int = state.get("page", 1)

        while source_index < len(self._sources):
            source = self._sources[source_index]
            src_type = source.get("type", "all")
            max_items = int(source.get("max_items") or _DEFAULT_MAX_ITEMS)

            # The page size must stay constant: Immich derives the offset from
            # page * size, so a smaller last page would re-read earlier assets.
            # The surplus is trimmed here instead.
            remaining = max_items - (page - 1) * self._batch_size
            if remaining <= 0:
                source_index += 1
                page = 1
                continue

            try:
                embedded = self._embedded_album_assets(source) if src_type == "album" and page == 1 else None
                if embedded is not None:
                    raw, has_next = embedded[:max_items], False
                else:
                    raw, has_next = self._search_page(source, page, self._batch_size)
                    raw = raw[:remaining]
            except Exception as exc:
                raise RuntimeError(
                    f"Immich fetch failed (source {source_index}, page {page}): {_error_detail(exc)}"
                ) from exc

            if not raw:
                # Source exhausted before max_items
                source_index += 1
                page = 1
                continue

            items = [i for i in (self._asset_to_item(a, project_id, self._skip(a, existing_hashes)) for a in raw) if i]

            if has_next and remaining > self._batch_size:
                return items, {"source_index": source_index, "page": page + 1}
            next_si = source_index + 1
            return items, ({"source_index": next_si, "page": 1} if next_si < len(self._sources) else None)

        return [], None

    def _skip(self, asset: dict, existing_hashes: dict[str, str] | None) -> bool:
        """True if the asset is unchanged relative to existing_hashes (skip thumbnail download)."""
        if not existing_hashes:
            return False
        asset_id = asset.get("id", "")
        checksum = asset.get("checksum") or asset_id
        return existing_hashes.get(f"immich://{asset_id}") == checksum

    # ── Fetch ──────────────────────────────────────────────────────────────────

    def fetch(self, project_id: str) -> Iterator[MaterialItem]:
        seen: set[str] = set()
        for source in self._sources:
            assets = self._source_assets(source)

            for asset in assets:
                asset_id = asset.get("id", "")
                if not asset_id or asset_id in seen:
                    continue
                seen.add(asset_id)
                item = self._asset_to_item(asset, project_id)
                if item is not None:
                    yield item

    def fetch_content(self, source_path: str) -> bytes:
        asset_id = source_path.removeprefix("immich://")
        size = self._thumbnail_size if self._thumbnail_size != "none" else "preview"
        resp = self._get(f"/api/assets/{asset_id}/thumbnail?size={size}")
        return resp.content

    def estimate_count(self) -> int | None:
        total = 0
        unknown = False
        for source in self._sources:
            src_type = source.get("type", "all")
            max_items = int(source.get("max_items") or _DEFAULT_MAX_ITEMS)
            if src_type == "album":
                try:
                    data = self._get(f"/api/albums/{_album_id(source)}?withoutAssets=true").json()
                    total += min(data.get("assetCount", 0), max_items)
                except Exception:
                    unknown = True
            else:
                # search/all: Immich's metadata-search `total` field is unreliable
                # when using size=1 (some versions return total=1). Cap at max_items
                # and signal unknown so the UI shows N/? rather than N/1.
                total += max_items
                unknown = True
        if unknown:
            return None
        return total or None

    def get_updated_ats(self, work_ids: list[str]) -> dict:
        from datetime import datetime, timezone
        result: dict = {}
        for source_path in work_ids:
            asset_id = source_path.removeprefix("immich://")
            try:
                data = self._get(f"/api/assets/{asset_id}").json()
                updated_str = data.get("updatedAt") or data.get("fileModifiedAt")
                if updated_str:
                    result[source_path] = datetime.fromisoformat(updated_str.replace("Z", "+00:00"))
            except Exception:
                result[source_path] = None
        return result

    def get_new_work_ids(self, existing: set[str]) -> list[str]:
        new_ids: list[str] = []
        seen: set[str] = set()
        for source in self._sources:
            assets = self._source_assets(source)
            for asset in assets:
                asset_id = asset.get("id", "")
                source_path = f"immich://{asset_id}"
                if source_path not in existing and source_path not in seen:
                    new_ids.append(source_path)
                    seen.add(source_path)
        return new_ids

    def fetch_by_ids(self, project_id: str, work_ids: list[str], **_kwargs) -> Iterator[MaterialItem]:
        for source_path in work_ids:
            asset_id = source_path.removeprefix("immich://")
            try:
                asset = self._get(f"/api/assets/{asset_id}").json()
                item = self._asset_to_item(asset, project_id)
                if item is not None:
                    yield item
            except Exception:
                log.exception("immich: failed to fetch asset %s", asset_id)

    # ── Writeback ──────────────────────────────────────────────────────────────

    def writeback(self, project_id: str, session: object, options: dict) -> dict:
        from sqlalchemy.orm import Session as _Session

        write_ratings = options.get("write_ratings", False)
        write_descriptions = options.get("write_descriptions", False)

        if not write_ratings and not write_descriptions:
            return {"updated": 0, "skipped": 0, "errors": []}

        from verdikt.storage.sqlite import (
            SQLiteChunkStore, SQLiteMaterialStore, SQLiteProjectStore, SQLiteRatingStore,
        )

        sess: _Session = session  # type: ignore[assignment]
        proj = SQLiteProjectStore(sess).get(project_id)
        mat_store = SQLiteMaterialStore(sess)
        chunk_store = SQLiteChunkStore(sess)
        rating_store = SQLiteRatingStore(sess)

        items = mat_store.list_by_source_plugin(project_id, self.plugin_name)
        dim_weights = {d.name: d.weight for d in proj.rating_dimensions} if proj else {}

        updated = skipped = 0
        errors: list[str] = []

        for item in items:
            asset_id = (item.source_path or "").removeprefix("immich://")
            if not asset_id:
                skipped += 1
                continue

            chunks = chunk_store.list_by_material(item.id)
            if not chunks:
                skipped += 1
                continue
            chunk = chunks[0]

            payload: dict = {}

            if write_ratings:
                ratings = [r for r in rating_store.list_by_chunk(chunk.id) if not r.skipped]
                if ratings:
                    per_rating_scores: list[float] = []
                    for r in ratings:
                        dim_score_values = list(r.dimension_scores.values())
                        if not dim_score_values:
                            continue
                        w_sum = sum(dim_weights.get(d, 1.0) for d in r.dimension_scores)
                        if w_sum == 0:
                            per_rating_scores.append(sum(dim_score_values) / len(dim_score_values))
                        else:
                            per_rating_scores.append(
                                sum(v * dim_weights.get(d, 1.0) for d, v in r.dimension_scores.items()) / w_sum
                            )
                    if per_rating_scores:
                        star = max(1, min(5, round(sum(per_rating_scores) / len(per_rating_scores))))
                        payload["rating"] = star

            if write_descriptions and chunk.description:
                try:
                    current = self._get(f"/api/assets/{asset_id}").json()
                    existing_desc = current.get("exifInfo", {}).get("description") or ""
                except Exception:
                    existing_desc = ""

                new_desc = _merge_description(existing_desc, chunk.description)
                payload["description"] = new_desc

            if not payload:
                skipped += 1
                continue

            try:
                self._update_asset(asset_id, payload)
                updated += 1
            except Exception as exc:
                errors.append(f"{asset_id}: {exc}")
                skipped += 1

        return {"updated": updated, "skipped": skipped, "errors": errors}

    # ── Immich API helpers ─────────────────────────────────────────────────────

    def _headers(self) -> dict:
        return {"x-api-key": self._api_key, "Accept": "application/json"}

    def _get(self, path: str) -> httpx.Response:
        resp = httpx.get(f"{self._base_url}{path}", headers=self._headers(), timeout=30.0)
        resp.raise_for_status()
        return resp

    def _post(self, path: str, body: dict) -> httpx.Response:
        resp = httpx.post(
            f"{self._base_url}{path}",
            headers={**self._headers(), "Content-Type": "application/json"},
            content=json.dumps(body),
            timeout=30.0,
        )
        resp.raise_for_status()
        return resp

    def _update_asset(self, asset_id: str, body: dict) -> None:
        """Update an asset via PATCH (Immich v3+; the only method in v4), else PUT."""
        def send(method: str) -> httpx.Response:
            return httpx.request(
                method,
                f"{self._base_url}/api/assets/{asset_id}",
                headers={**self._headers(), "Content-Type": "application/json"},
                content=json.dumps(body),
                timeout=30.0,
            )

        resp = send(self._update_method)
        if self._update_method == "PATCH" and resp.status_code in (404, 405):
            resp = send("PUT")
            if resp.is_success:
                self._update_method = "PUT"
        resp.raise_for_status()

    # ── Asset enumeration ──────────────────────────────────────────────────────

    def _embedded_album_assets(self, source: dict) -> list[dict] | None:
        """Assets embedded in the album response, or None if the server omits them.

        Immich dropped `assets` from the album response in v3. Older servers must keep
        using it: their search only covers the user's own and partner assets, so it
        would miss other people's photos in shared albums.
        """
        return self._get(f"/api/albums/{_album_id(source)}").json().get("assets")

    def _search_page(self, source: dict, page: int, size: int) -> tuple[list[dict], bool]:
        """Fetch one page of a source via the search API. Returns (assets, has_next_page)."""
        src_type = source.get("type", "all")
        path = "/api/search/metadata"
        body: dict = {"type": "IMAGE", "page": page, "size": size}
        if src_type == "album":
            body["albumIds"] = [_album_id(source)]
        elif src_type == "search":
            # Free-text queries only exist on the smart endpoint; /search/metadata
            # silently ignores `query` and returns the whole library.
            query = (source.get("query") or "").strip()
            if not query:
                raise ValueError("search source has no query")
            path = "/api/search/smart"
            body["query"] = query
        result = self._post(path, body).json().get("assets", {})
        return result.get("items", []), result.get("nextPage") is not None

    def _source_assets(self, source: dict) -> list[dict]:
        """All assets of a source, up to its max_items. Raises RuntimeError on failure."""
        max_items = int(source.get("max_items") or _DEFAULT_MAX_ITEMS)
        try:
            if source.get("type") == "album":
                embedded = self._embedded_album_assets(source)
                if embedded is not None:
                    return embedded[:max_items]
            assets: list[dict] = []
            page = 1
            has_next = True
            while has_next and len(assets) < max_items:
                # Constant page size — see ingest_batch.
                items, has_next = self._search_page(source, page, _PAGE_SIZE)
                if not items:
                    break
                assets.extend(items)
                page += 1
            return assets[:max_items]
        except Exception as exc:
            raise RuntimeError(f"Immich fetch failed: {_error_detail(exc)}") from exc

    # ── Asset → MaterialItem ───────────────────────────────────────────────────

    def _asset_to_item(self, asset: dict, project_id: str, skip_content: bool = False) -> MaterialItem | None:
        asset_id = asset.get("id", "")
        if not asset_id:
            return None

        original_name = asset.get("originalFileName", asset_id)
        work_title = Path(original_name).stem

        thumbnail_size = self._thumbnail_size
        if skip_content or thumbnail_size == "none":
            content = b""
            content_is_remote = True
        else:
            try:
                content = self._get(f"/api/assets/{asset_id}/thumbnail?size={thumbnail_size}").content
                content_is_remote = False
            except Exception:
                log.exception("immich: failed to fetch thumbnail for asset %s", asset_id)
                content = b""
                content_is_remote = True

        return MaterialItem(
            project_id=project_id,
            source_plugin=self.plugin_name,
            source_path=f"immich://{asset_id}",
            url=f"{self._base_url}/photos/{asset_id}",
            work_title=work_title,
            content=content,
            content_is_remote=content_is_remote,
            content_hash=asset.get("checksum") or asset_id,
            domain=Domain.IMAGE,
            content_type=ContentType.JPEG,
            plugin_metadata={
                "asset_id": asset_id,
                "base_url": self._base_url,
                "original_filename": original_name,
                "file_created_at": asset.get("fileCreatedAt", ""),
            },
        )


def _album_id(source: dict) -> str:
    """The source's album ID, taken from an Immich album link if one was entered."""
    value = (source.get("album_id") or "").strip()
    if not value:
        raise ValueError("album source has no album ID")
    link = re.search(r"(?:^|/)albums/([\w-]+)", value)
    if link:
        return link.group(1)
    if not re.fullmatch(r"[\w-]+", value):
        raise ValueError("not an album link or ID; open the album in Immich and copy its address (.../albums/<id>)")
    return value


def _error_detail(exc: Exception) -> str:
    """Error text for the UI, preferring Immich's own message over httpx's generic one."""
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            message = exc.response.json().get("message")
        except Exception:
            message = None
        if message:
            return f"HTTP {exc.response.status_code}: {message}"
    return str(exc)


def _merge_description(existing: str, verdikt_desc: str) -> str:
    """Merge a Verdikt description into an existing Immich description.

    - Replaces any existing '#verdikt:' line (idempotent)
    - Appends '#verdikt: ...' if no such line exists
    """
    verdikt_line = f"#verdikt: {verdikt_desc}"
    if not existing:
        return verdikt_line
    lines = existing.splitlines()
    replaced = False
    new_lines: list[str] = []
    for line in lines:
        if line.strip().startswith("#verdikt:"):
            new_lines.append(verdikt_line)
            replaced = True
        else:
            new_lines.append(line)
    if not replaced:
        new_lines.append(verdikt_line)
    return "\n".join(new_lines)
