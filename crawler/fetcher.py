"""
fetcher.py — HTTP Fetcher (Phase 1)

Responsible for making a single HTTP GET request to a URL and
returning the raw HTML content.

Uses httpx (sync client) with a configurable timeout.
In later phases this will handle retries, exponential backoff,
and per-domain rate limiting.
"""

import httpx


# How long to wait (seconds) before giving up on a request.
DEFAULT_TIMEOUT = 10.0

# User-Agent sent with every request so servers know who we are.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

def fetch_page(url: str, timeout: float = DEFAULT_TIMEOUT) -> tuple[int | None, str | None]:

    """
    Perform a synchronous HTTP GET request and return the status code and HTML body.
    """
    headers = {"User-Agent": USER_AGENT}
    try:
        response = httpx.get(url, headers=headers, timeout=timeout, follow_redirects=True)
    except httpx.TimeoutException:
        print(f"[FETCHER] Timeout fetching {url}")
        return None, None
    except httpx.RequestError as exc:
        print(f"[FETCHER] Network error fetching {url}: {exc}")
        return None, None

    if response.status_code >= 400:
        print(f"[FETCHER] HTTP error {response.status_code} for {url}")
        return response.status_code, None
    if "html" not in response.headers.get("content-type", "").lower():
        return response.status_code, None
    return response.status_code, response.text



def fetch(url: str, timeout: float = DEFAULT_TIMEOUT) -> str | None:
    """
    Perform a synchronous HTTP GET request and return the HTML body.

    Parameters
    ----------
    url : str
        The URL to fetch.
    timeout : float
        Request timeout in seconds. Defaults to DEFAULT_TIMEOUT.

    Returns
    -------
    str | None
        The decoded response body if the request succeeded (HTTP 200),
        or None on any error (network failure, timeout, non-200 status).
    """
    headers = {"User-Agent": USER_AGENT}

    try:
        response = httpx.get(url, headers=headers, timeout=timeout, follow_redirects=True)
        response.raise_for_status()  # raises httpx.HTTPStatusError on 4xx/5xx
        return response.text

    except httpx.HTTPStatusError as exc:
        print(f"[FETCHER] HTTP error {exc.response.status_code} for {url}")
    except httpx.TimeoutException:
        print(f"[FETCHER] Timeout fetching {url}")
    except httpx.RequestError as exc:
        # Covers DNS failures, connection resets, etc.
        print(f"[FETCHER] Network error fetching {url}: {exc}")

    return None
