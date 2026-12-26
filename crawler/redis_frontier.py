"""
redis_frontier.py — Redis-backed domain-priority URL frontier (Phase 3).

A faithful port of crawler/frontier.py (virtual-time fair queueing) onto Redis,
so that several processes can share one frontier without ever handing the same
URL to two workers.

──────────────────────────────────────────────────────────────────────
How the in-memory structures map onto Redis
──────────────────────────────────────────────────────────────────────
  in-memory (Frontier)                  Redis (this file)
  ───────────────────────────────────   ───────────────────────────────────
  _seen            set[url]             SET     {p}seen
  _domain_queues   dict[dom, deque]     LIST    {p}q:<domain>       (FIFO)
  _heap            min-heap             ZSET    {p}domains          (score = priority)
  _domain_counts   dict[dom, int]       HASH    {p}counts
  _insertion_order dict[dom, int]       HASH    {p}order  (+ STRING {p}seq counter)
  _global_min_count int                 STRING  {p}floor            (virtual-time floor)
  queue_size()     sum(len(q))          STRING  {p}pending          (counter)
  (new for workers)                     STRING  {p}inflight         (URLs popped, not yet finished)

The heap entry (virtual_count, insertion_order, domain) becomes ONE sorted-set
score:   score = virtual_count * ORDER_BASE + insertion_order
Redis orders by score, so lowest virtual count wins and ties go to the domain
seen first — exactly the heap's tuple ordering.

──────────────────────────────────────────────────────────────────────
Why Lua scripts
──────────────────────────────────────────────────────────────────────
add() and next() are each several Redis commands that must behave as ONE step
(pop a domain, pop its URL, advance the floor, re-queue the domain). Between
two separate commands another worker could interleave and, for example, pop the
same URL. Redis runs a Lua script as a single uninterruptible operation, so the
scheduler stays correct with any number of workers.

──────────────────────────────────────────────────────────────────────
Namespaces
──────────────────────────────────────────────────────────────────────
Every crawl uses its own namespace (a random id by default), so one crawl's
"seen" set never blocks another crawl from fetching the same URL — matching the
old behaviour of one Frontier() per run_crawl(). Workers that should share one
crawl simply pass the same namespace. The namespace sits inside {braces}: Redis
Cluster hashes only that part, which keeps all keys of a crawl in one slot.
Keys expire after KEY_TTL_SECONDS so an abandoned crawl cleans itself up.

Limits: up to ORDER_BASE (10 million) distinct domains and ~900 million
scheduling steps per namespace (scores must stay exact as doubles, < 2**53).
"""

import os
import uuid
from urllib.parse import urlparse

import redis

from crawler.urls import normalize_url

ORDER_BASE = 10_000_000          # score = virtual_count * ORDER_BASE + domain order
KEY_TTL_SECONDS = 24 * 60 * 60   # abandoned crawls disappear after a day

# KEYS: 1 seen  2 domains  3 counts  4 order  5 seq  6 floor  7 pending
# ARGV: 1 url   2 domain   3 queue_key  4 order_base  5 ttl
_ADD_LUA = """
if redis.call('SADD', KEYS[1], ARGV[1]) == 0 then
  return 0                                   -- already seen: duplicate
end
redis.call('RPUSH', ARGV[3], ARGV[1])        -- per-domain FIFO queue
redis.call('INCR', KEYS[7])                  -- pending counter

-- _push_domain: only if the domain is not already waiting in the "heap"
if not redis.call('ZSCORE', KEYS[2], ARGV[2]) then
  local order = redis.call('HGET', KEYS[4], ARGV[2])
  if not order then                          -- first time we see this domain
    order = redis.call('INCR', KEYS[5]) - 1
    redis.call('HSET', KEYS[4], ARGV[2], order)
  end
  local count = tonumber(redis.call('HGET', KEYS[3], ARGV[2]) or '0')
  local floor = tonumber(redis.call('GET', KEYS[6]) or '0')
  local virtual_count = math.max(count, floor)        -- clamp to the floor
  redis.call('ZADD', KEYS[2], string.format('%.0f', virtual_count * tonumber(ARGV[4]) + tonumber(order)), ARGV[2])
end

for i = 1, 7 do redis.call('EXPIRE', KEYS[i], ARGV[5]) end
redis.call('EXPIRE', ARGV[3], ARGV[5])
return 1
"""

# KEYS: 1 domains  2 counts  3 order  4 floor  5 pending  6 inflight
# ARGV: 1 order_base  2 queue_key_prefix  3 ttl
_NEXT_LUA = """
local base = tonumber(ARGV[1])
while true do
  local popped = redis.call('ZPOPMIN', KEYS[1])          -- domain with the lowest score
  if #popped == 0 then return false end                  -- frontier empty
  local domain = popped[1]
  local raw_count = math.floor(tonumber(popped[2]) / base)

  -- pop-time clamp, then advance the floor (it only ever moves forward)
  local floor = tonumber(redis.call('GET', KEYS[4]) or '0')
  local effective = math.max(raw_count, floor)
  floor = effective + 1
  redis.call('SET', KEYS[4], floor)

  local queue_key = ARGV[2] .. domain
  local url = redis.call('LPOP', queue_key)
  if url then
    redis.call('DECR', KEYS[5])
    redis.call('INCR', KEYS[6])                          -- this URL is now being worked on
    redis.call('EXPIRE', KEYS[6], ARGV[3])
    if redis.call('LLEN', queue_key) > 0 then            -- domain still has work: re-push
      local count = tonumber(redis.call('HGET', KEYS[2], domain) or '0')
      local order = tonumber(redis.call('HGET', KEYS[3], domain))
      redis.call('ZADD', KEYS[1], string.format('%.0f', math.max(count, floor) * base + order), domain)
    end
    return url
  end
  -- empty queue for this domain: drop the stale entry and try the next domain
end
"""


def _domain(url: str) -> str:
    return urlparse(url).netloc


# Atomic "is the whole crawl done?" check.  It must be ONE step: reading `pending` and
# `inflight` with two separate commands can see (0, 0) while another worker has just
# popped the last URL and is about to add more links.
# KEYS: 1 pending  2 inflight
_FINISHED_LUA = """
local pending  = tonumber(redis.call('GET', KEYS[1]) or '0')
local inflight = tonumber(redis.call('GET', KEYS[2]) or '0')
if pending <= 0 and inflight <= 0 then return 1 end
return 0
"""


class RedisFrontier:
    """Same interface as crawler.frontier.Frontier, but the state lives in Redis."""

    def __init__(
        self,
        namespace: str | None = None,
        url: str | None = None,
        client: "redis.Redis | None" = None,
    ) -> None:
        self._r = client or redis.Redis.from_url(
            url or os.getenv("REDIS_URL", "redis://localhost:6379/0"),
            decode_responses=True,
        )
        self.namespace = namespace or uuid.uuid4().hex
        self._p = f"crawl:{{{self.namespace}}}:"          # e.g. crawl:{3f2a...}:
        self._queue_prefix = self._p + "q:"
        self._keys = {name: self._p + name for name in
                      ("seen", "domains", "counts", "order", "seq", "floor", "pending", "inflight")}
        self._add_script = self._r.register_script(_ADD_LUA)
        self._next_script = self._r.register_script(_NEXT_LUA)
        self._finished_script = self._r.register_script(_FINISHED_LUA)

    # ---------- the Frontier interface ----------
    def add(self, url: str) -> bool:
        """Queue a URL. Returns False for duplicates and unusable URLs."""
        url = normalize_url(url)
        if url is None:
            return False
        domain = _domain(url)
        k = self._keys
        added = self._add_script(
            keys=[k["seen"], k["domains"], k["counts"], k["order"], k["seq"], k["floor"], k["pending"]],
            args=[url, domain, self._queue_prefix + domain, ORDER_BASE, KEY_TTL_SECONDS],
        )
        return bool(added)

    def next(self) -> str | None:
        """Atomically take the next URL (lowest-virtual-count domain first)."""
        k = self._keys
        return self._next_script(
            keys=[k["domains"], k["counts"], k["order"], k["floor"], k["pending"], k["inflight"]],
            args=[ORDER_BASE, self._queue_prefix, KEY_TTL_SECONDS],
        ) or None

    def task_done(self) -> None:
        """Tell the frontier a popped URL is fully handled (its links already added).

        Call this AFTER adding the page's links, never before: that ordering is what
        lets is_finished() prove no more work can appear."""
        self._r.decr(self._keys["inflight"])

    def is_finished(self) -> bool:
        """True when nothing is queued AND nothing is being worked on, i.e. the crawl is over."""
        k = self._keys
        return bool(self._finished_script(keys=[k["pending"], k["inflight"]]))

    def total_crawled(self) -> int:
        """Successfully crawled pages across all workers."""
        return sum(int(c) for c in self._r.hvals(self._keys["counts"]))

    def mark_crawled(self, url: str) -> None:
        """Count a successful crawl so the domain sinks in priority."""
        self._r.hincrby(self._keys["counts"], _domain(url), 1)

    # ---------- inspection ----------
    def is_empty(self) -> bool:
        return self.queue_size() == 0

    def seen_count(self) -> int:
        return int(self._r.scard(self._keys["seen"]))

    def queue_size(self) -> int:
        return max(int(self._r.get(self._keys["pending"]) or 0), 0)

    def domain_stats(self) -> dict[str, int]:
        counts = {d: int(c) for d, c in self._r.hgetall(self._keys["counts"]).items()}
        return dict(sorted(counts.items(), key=lambda kv: kv[1], reverse=True))

    # ---------- housekeeping ----------
    def ping(self) -> bool:
        return bool(self._r.ping())

    def close(self) -> None:
        """Delete every key of this crawl (call when the crawl is finished)."""
        batch = []
        for key in self._r.scan_iter(match=self._p + "*", count=500):
            batch.append(key)
            if len(batch) >= 500:
                self._r.delete(*batch)
                batch = []
        if batch:
            self._r.delete(*batch)
