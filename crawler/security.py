"""
security.py — SSRF protection.

The API lets a caller choose which URLs the server will fetch. Without a
check, a caller could point the crawler at http://127.0.0.1:5432, the cloud
metadata service (169.254.169.254) or other internal hosts. A URL is "safe"
only if every address its hostname resolves to is a public, routable one.

Known limitation: the check resolves DNS, then httpx resolves it again when
connecting. A hostile DNS server could answer differently the second time
(DNS rebinding). Closing that gap needs a custom transport that connects to
the already-validated IP; that is left for the hardening phase.

Set ALLOW_PRIVATE_HOSTS=true to disable the check (local testing only).
"""

import ipaddress
import os
import socket
from urllib.parse import urlparse


def allow_private() -> bool:
    return os.getenv("ALLOW_PRIVATE_HOSTS", "false").lower() == "true"


def is_safe_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if allow_private():
        return True
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 80, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.version == 6 and ip.ipv4_mapped:      # ::ffff:127.0.0.1
            ip = ip.ipv4_mapped
        if not ip.is_global:                        # private, loopback, link-local, reserved...
            return False
    return True
