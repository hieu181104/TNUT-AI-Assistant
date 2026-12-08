import ipaddress
import os
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (HTTPRedirectHandler, HTTPSHandler, ProxyHandler,
                            Request, build_opener)

MAX_HTML_BYTES = 2_000_000


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _allowed_domain(host: str) -> bool:
    rules = [v.strip().lower().strip(".") for v in os.getenv(
        "RAG_URL_ALLOWED_HOSTS", "tnut.edu.vn,*.tnut.edu.vn"
    ).split(",") if v.strip()]
    return any(host == rule or (
        rule.startswith("*.") and host.endswith(rule[1:])
        and host != rule[2:]
    ) for rule in rules)


def validate_trusted_https_url(url: str) -> str:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower().strip(".")
    if (parsed.scheme.lower() != "https" or not host or parsed.username
            or parsed.password or parsed.port not in (None, 443)
            or not _allowed_domain(host)):
        raise ValueError("URL must be HTTPS on an explicitly permitted university host")
    # Refuse non-public DNS answers. Network firewalls are still required in prod.
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if not addresses or any(
            not ipaddress.ip_address(item[4][0]).is_global for item in addresses
        ):
            raise ValueError("URL resolves to an unsafe network address")
    except socket.gaierror as exc:
        raise ValueError("Cannot resolve trusted URL host") from exc
    return url


def fetch_trusted_html(url: str) -> str:
    import trafilatura

    validate_trusted_https_url(url)
    request = Request(url, headers={
        "User-Agent": "TNUT-RAG-Indexer/1.0",
        "Accept": "text/html,application/xhtml+xml",
    })
    # No proxies inherited from environment; never follow redirects.
    opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler())
    try:
        with opener.open(request, timeout=8) as response:
            mime = response.headers.get_content_type()
            if mime not in ("text/html", "application/xhtml+xml"):
                raise ValueError("Only HTML web pages are supported for URL ingestion")
            payload = response.read(MAX_HTML_BYTES + 1)
            if len(payload) > MAX_HTML_BYTES:
                raise ValueError("HTML exceeds safe ingestion size")
            charset = response.headers.get_content_charset() or "utf-8"
    except (HTTPError, URLError, TimeoutError) as exc:
        raise ValueError("Could not fetch the approved URL; redirects are blocked") from exc

    html = payload.decode(charset, errors="replace")
    extracted = trafilatura.extract(html, include_tables=True, output_format="txt")
    if not extracted or len(extracted.strip()) < 40:
        raise ValueError("No readable main text extracted from this HTML page")
    return extracted
