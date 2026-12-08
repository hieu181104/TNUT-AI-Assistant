import os
from urllib.parse import urlsplit

def public_source_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().strip(".")
        if (parsed.scheme != "https" or not host or parsed.username
                or parsed.password or parsed.port not in (None, 443)):
            return None
        rules = [r.strip().lower().strip(".") for r in os.getenv(
            "RAG_PUBLIC_SOURCE_HOSTS", "tnut.edu.vn,*.tnut.edu.vn"
        ).split(",") if r.strip()]
        if any(host == r or (r.startswith("*.") and host.endswith(r[1:])) for r in rules):
            return url
    except ValueError:
        return None
    return None
