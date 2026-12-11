"""Shared provider probe and capability refresh helpers (used by ``admin.providers`` and ``cli``)."""

import time
from typing import Any, cast

import httpx
from pydantic import BaseModel

from yggdrasil.config import APP_CONFIG
from yggdrasil.crypto import decrypt
from yggdrasil.db.models import Provider
from yggdrasil.llm.catalog import Catalog, upstream_caps


class ProviderProbe(BaseModel):
    ok: bool
    status_code: int | None = None
    latency_ms: int
    model_count: int | None = None
    error: str | None = None


class _ModelsError(Exception):
    def __init__(self, error: str, status_code: int | None = None) -> None:
        super().__init__(error)
        self.error, self.status_code = error, status_code


async def _get_models(client: httpx.AsyncClient, url: str, headers: dict[str, str]) -> tuple[int, list[dict[str, Any]]]:
    try:
        resp = await client.get(url, headers=headers)
    except httpx.HTTPError as e:
        raise _ModelsError(f"{type(e).__name__}: {e}") from e
    if resp.status_code >= 400:
        raise _ModelsError(resp.text[:500] or resp.reason_phrase, resp.status_code)
    try:
        data = resp.json().get("data", [])
    except (ValueError, AttributeError) as e:
        raise _ModelsError(f"无法解析 /models 响应: {e}", resp.status_code) from e
    if not isinstance(data, list):
        raise _ModelsError("无法解析 /models 响应: data 不是列表", resp.status_code)
    return resp.status_code, [m for m in cast(list[Any], data) if isinstance(m, dict) and "id" in m]


async def fetch_models(p: Provider) -> tuple[ProviderProbe, list[str], dict[str, dict[str, Any]]]:
    """Model ids plus the capabilities the provider itself reports (empty unless OpenRouter-style).

    OpenRouter lists only text-output models by default, so when items carry ``architecture`` the
    image-output models are fetched too and merged.
    """
    headers = {"User-Agent": APP_CONFIG.llm_user_agent, **p.headers}
    if p.api_key_enc:
        headers["Authorization"] = f"Bearer {decrypt(p.api_key_enc)}"
    url = f"{p.base_url.rstrip('/')}/models"
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=10)) as client:
            status, items = await _get_models(client, url, headers)
            if any(upstream_caps(str(m["id"]), m) is not None for m in items):
                _, extra = await _get_models(client, f"{url}?output_modalities=image", headers)
                items += extra
    except _ModelsError as e:
        latency = int((time.perf_counter() - started) * 1000)
        return ProviderProbe(ok=False, status_code=e.status_code, latency_ms=latency, error=e.error), [], {}
    latency = int((time.perf_counter() - started) * 1000)
    ids = sorted({str(m["id"]) for m in items})
    upstream = {str(m["id"]): c.model_dump() for m in items if (c := upstream_caps(str(m["id"]), m))}
    probe = ProviderProbe(ok=True, status_code=status, latency_ms=latency, model_count=len(ids))
    return probe, ids, upstream


def apply_caps(p: Provider, catalog: Catalog | None) -> None:
    """Recompute ``model_caps`` from aliases, the stored upstream caps and models.dev."""
    aliases = {str(k): str(v) for k, v in (p.model_aliases or {}).items()}
    upstream = p.upstream_caps or {}
    if catalog is not None:
        p.model_caps = catalog.resolve([str(m) for m in p.models or ()], aliases, upstream)
    elif upstream:
        # models.dev unreachable: still take what the provider reports, keep the rest from last time.
        p.model_caps = {**(p.model_caps or {}), **{k: v for k, v in upstream.items() if k not in aliases}}
