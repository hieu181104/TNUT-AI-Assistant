"""
Ghi nhớ các bài viết từ Portal đã được kiểm tra và xác định là không có nội dung nào có thể nhập vào hệ thống.
Hãy xóa tệp `storage/portal_skip_cache.json` (hoặc sử dụng tham số `--ignore-skip-cache`) để buộc chương trình thực hiện kiểm tra lại từ đầu.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
CACHE_FILE = BASE_DIR / "storage" / "portal_skip_cache.json"
MAX_ENTRIES = 5000
_ID = re.compile(r"/listbaiviet/(tb|hd)/page/\d+/baivietct/(-?\d+)/?$")


def _ttl_seconds() -> float:
    try:
        days = float(os.getenv("PORTAL_SKIP_CACHE_DAYS", "14"))
    except ValueError:
        days = 14.0
    return max(0.0, days) * 86400


def _key(url: str) -> str | None:
    match = _ID.search(url or "")
    return f"{match.group(1)}:{match.group(2)}" if match else None


def capabilities(include_html: bool, include_office: bool) -> list[str]:
    # "portal_file"/"image" = links to Portal-hosted files and image-only articles. Older cache
    # entries lack them, so those articles are re-inspected once after upgrading.
    return (["pdf", "portal_file", "image"] + (["html"] if include_html else [])
            + (["office"] if include_office else []))


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def known_unusable(url: str, caps: list[str], *, path: Path | None = None,
                   now: float | None = None) -> str | None:
    """Reason string when this article was already checked with >= these capabilities."""
    key = _key(url)
    if key is None:
        return None
    entry = _load(path or CACHE_FILE).get(key)
    if not isinstance(entry, dict):
        return None
    ttl = _ttl_seconds()
    if ttl <= 0 or (now or time.time()) - float(entry.get("ts", 0)) > ttl:
        return None
    if not set(caps) <= set(entry.get("caps", [])):
        return None
    return str(entry.get("reason", "unusable"))


def remember_unusable(url: str, reason: str, caps: list[str], *,
                      path: Path | None = None, now: float | None = None) -> None:
    key = _key(url)
    if key is None:
        return
    target = path or CACHE_FILE
    stamp = now or time.time()
    data = _load(target)
    ttl = _ttl_seconds()
    data = {k: v for k, v in data.items()
            if isinstance(v, dict) and stamp - float(v.get("ts", 0)) <= ttl}
    data[key] = {"reason": reason, "caps": sorted(set(caps)), "ts": stamp}
    if len(data) > MAX_ENTRIES:
        newest = sorted(data.items(), key=lambda kv: kv[1]["ts"], reverse=True)[:MAX_ENTRIES]
        data = dict(newest)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass  # the cache is only an optimisation
