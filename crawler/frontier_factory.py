"""
frontier_factory.py — choose the frontier backend from the environment.

  FRONTIER_BACKEND=memory   (default) in-process Frontier; no Redis needed
  FRONTIER_BACKEND=redis    RedisFrontier; reads REDIS_URL

Keeping "memory" as the default means unit tests and quick local runs still
work without Redis, while Docker Compose switches the app to Redis.
"""

import os

from crawler.frontier import Frontier


def backend_name() -> str:
    return os.getenv("FRONTIER_BACKEND", "memory").strip().lower()


def make_frontier(namespace: str | None = None):
    """Return a frontier for one crawl. `namespace` is only used by Redis."""
    backend = backend_name()
    if backend == "memory":
        return Frontier()
    if backend == "redis":
        from crawler.redis_frontier import RedisFrontier   # import lazily: Redis is optional
        return RedisFrontier(namespace=namespace)
    raise ValueError(f"Unknown FRONTIER_BACKEND={backend!r} (use 'memory' or 'redis')")


def check_backend() -> str | None:
    """Return None if the configured backend is usable, else a human-readable problem."""
    backend = backend_name()
    if backend == "memory":
        return None
    if backend != "redis":
        return f"Unknown FRONTIER_BACKEND={backend!r}"
    try:
        import redis
        redis.Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"),
                             socket_connect_timeout=2).ping()
        return None
    except Exception as exc:                  # connection refused, auth failed, bad URL ...
        return f"Redis is not reachable: {exc.__class__.__name__}"
