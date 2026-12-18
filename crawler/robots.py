"""
robots.py — robots.txt handling, cached per origin for the life of a crawl.

Follows RFC 9309:
  * robots.txt missing (4xx)            -> everything allowed
  * robots.txt unreachable (5xx/errors) -> everything disallowed (be conservative)
"""

from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from crawler.fetcher import fetch_text

MAX_CRAWL_DELAY = 10.0   # never let a site make us sleep longer than this


class RobotsCache:
    def __init__(self, agent: str = "*") -> None:
        self._agent = agent
        self._parsers: dict[str, RobotFileParser] = {}

    def _parser_for(self, url: str) -> RobotFileParser:
        parts = urlparse(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._parsers:
            rp = RobotFileParser()
            status, text = fetch_text(f"{origin}/robots.txt")
            if status is not None and status < 400 and text is not None:
                rp.parse(text.splitlines())
            elif status is not None and status < 500:
                rp.allow_all = True
            else:
                rp.disallow_all = True
            self._parsers[origin] = rp
        return self._parsers[origin]

    def allowed(self, url: str) -> bool:
        return self._parser_for(url).can_fetch(self._agent, url)

    def crawl_delay(self, url: str) -> float:
        delay = self._parser_for(url).crawl_delay(self._agent)
        return min(float(delay), MAX_CRAWL_DELAY) if delay else 0.0
