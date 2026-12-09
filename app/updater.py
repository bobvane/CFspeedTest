from __future__ import annotations

import json
import logging
import urllib.request

from . import __version__

log = logging.getLogger(__name__)

CACHE_SECONDS = 300
_cache: dict = {"at": 0.0, "data": None}


def parse_version(text: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in str(text).lstrip("v").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def fetch_latest_release() -> dict | None:
    url = "https://api.github.com/repos/bobvane/CFspeedTest/releases/latest"
    request = urllib.request.Request(url, headers={"User-Agent": "cfip-nas"})
    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            data = json.load(response)
    except Exception as exc:  # noqa: BLE001 - 网络失败不影响页面
        log.debug("检查更新失败：%s", exc)
        return None
    tag = str(data.get("tag_name") or "").lstrip("v")
    if not tag:
        return None
    return {"tag": tag, "url": data.get("html_url"), "name": data.get("name")}


def check(force: bool = False) -> dict:
    now = __import__("time").time()
    if not force and _cache["data"] and now - _cache["at"] < CACHE_SECONDS:
        return _cache["data"]

    info = fetch_latest_release()
    result: dict = {
        "current": __version__,
        "latest": None,
        "has_update": False,
        "url": None,
    }
    if info:
        latest = info["tag"]
        result = {
            "current": __version__,
            "latest": latest,
            "has_update": parse_version(latest) > parse_version(__version__),
            "url": info.get("url"),
        }
    _cache["at"] = now
    _cache["data"] = result
    return result
