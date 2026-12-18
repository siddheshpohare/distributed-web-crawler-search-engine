"""
urls.py — URL normalisation shared by the frontier and the parser.

Two URLs that point at the same page must map to the same string, otherwise
the frontier fetches the page twice. Rules applied:

  * scheme and host are lower-cased (they are case-insensitive)
  * default ports (:80 for http, :443 for https) are dropped
  * credentials (user:pass@) and fragments (#x) are dropped
  * a trailing slash is removed from non-root paths  (/a/ == /a)
  * tracking query parameters (utm_*, fbclid, gclid, ...) are removed
  * remaining query parameters are sorted

The path itself is NOT lower-cased: paths are case-sensitive, so /About and
/about may be different pages.
"""

from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

ALLOWED_SCHEMES = {"http", "https"}
DEFAULT_PORTS = {"http": 80, "https": 443}

TRACKING_PARAMS = {"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid", "igshid", "ref_src"}

# Links to these are not HTML, so fetching them is wasted bandwidth.
BINARY_EXTENSIONS = {
    ".pdf", ".zip", ".gz", ".tar", ".rar", ".7z", ".exe", ".dmg", ".iso", ".apk",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp", ".tiff",
    ".mp3", ".wav", ".ogg", ".mp4", ".avi", ".mov", ".mkv", ".webm",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv", ".bin",
    ".css", ".js", ".woff", ".woff2", ".ttf", ".eot",
}


def normalize_url(url: str) -> str | None:
    """Return the canonical form of `url`, or None if it should be discarded."""
    try:
        parsed = urlparse(url.strip())
        port = parsed.port
    except ValueError:
        return None

    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ALLOWED_SCHEMES or not host:
        return None

    if ":" in host:                       # IPv6 literal needs brackets
        host = f"[{host}]"
    netloc = host if port in (None, DEFAULT_PORTS[scheme]) else f"{host}:{port}"

    path = parsed.path or "/"
    if len(path) > 1:
        path = path.rstrip("/") or "/"

    query = sorted(
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    )
    return urlunparse((scheme, netloc, path, "", urlencode(query), ""))


def has_binary_extension(url: str) -> bool:
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in BINARY_EXTENSIONS)
