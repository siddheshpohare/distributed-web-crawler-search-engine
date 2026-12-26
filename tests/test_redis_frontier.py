"""RedisFrontier must behave exactly like the in-memory Frontier, and stay correct under concurrency.

These tests need a Redis server (default redis://localhost:6379/15, override with TEST_REDIS_URL)
and are skipped automatically when none is reachable.
"""
import os
import random
import threading
import uuid

import pytest
import redis
from fastapi.testclient import TestClient

from crawler.frontier import Frontier
from crawler.redis_frontier import RedisFrontier

REDIS_URL = os.getenv("TEST_REDIS_URL", "redis://localhost:6379/15")


@pytest.fixture(scope="module")
def r():
    client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    try:
        client.ping()
    except redis.exceptions.RedisError:
        pytest.skip("no Redis server available")
    return client


@pytest.fixture
def rf(r):
    frontier = RedisFrontier(namespace=f"t{uuid.uuid4().hex[:8]}", client=r)
    yield frontier
    frontier.close()


def scripted_crawl(frontier, seed: int) -> list:
    """Drive a frontier like the engine does: next -> mark_crawled -> add discovered links.
    Domains d3..d5 stay dormant until step 100 (exercises the virtual-time floor)."""
    rng = random.Random(seed)
    domains = [f"d{i}.example" for i in range(6)]
    for i in range(30):
        frontier.add(f"https://{domains[0]}/seed{i}")
    for d in domains[1:3]:
        for i in range(5):
            frontier.add(f"https://{d}/seed{i}")
    order = []
    for step in range(400):
        url = frontier.next()
        order.append(url)
        if url is None:
            break
        if rng.random() < 0.85:                       # some fetches fail
            frontier.mark_crawled(url)
        for _ in range(rng.randint(0, 3)):
            d = rng.choice(domains[:3] if step < 100 else domains)
            frontier.add(f"https://{d}/p{rng.randint(0, 200)}")
    return order


@pytest.mark.parametrize("seed", [1, 2, 3, 42, 2026])
def test_identical_to_in_memory_frontier(r, seed):
    expected_frontier = Frontier()
    expected = scripted_crawl(expected_frontier, seed)

    rf = RedisFrontier(namespace=f"parity{seed}{uuid.uuid4().hex[:6]}", client=r)
    try:
        actual = scripted_crawl(rf, seed)
        assert actual == expected                                   # same URLs, same order
        assert rf.queue_size() == expected_frontier.queue_size()
        assert rf.seen_count() == expected_frontier.seen_count()
        assert rf.domain_stats() == expected_frontier.domain_stats()
    finally:
        rf.close()


def test_dedup_and_normalisation(rf):
    assert rf.add("https://E.com/a") is True
    assert rf.add("https://e.com/a/") is False
    assert rf.add("https://e.com/a?utm_source=x") is False
    assert rf.add("mailto:x@y.z") is False
    assert rf.seen_count() == 1 and rf.queue_size() == 1


def test_empty_and_exhaustion(rf):
    assert rf.next() is None and rf.is_empty()
    rf.add("https://a.com/1")
    assert not rf.is_empty()
    assert rf.next() == "https://a.com/1" and rf.next() is None and rf.is_empty()


def test_namespaces_are_isolated(r):
    a, b = RedisFrontier(namespace="isoA" + uuid.uuid4().hex[:6], client=r), RedisFrontier(namespace="isoB" + uuid.uuid4().hex[:6], client=r)
    try:
        assert a.add("https://x.com/1") and b.add("https://x.com/1")      # same URL, independent crawls
    finally:
        a.close(); b.close()


def test_close_deletes_every_key(r):
    f = RedisFrontier(namespace="clean" + uuid.uuid4().hex[:6], client=r)
    for i in range(20):
        f.add(f"https://d{i % 4}.com/{i}")
    f.next(); f.mark_crawled("https://d0.com/0")
    assert list(r.scan_iter(match=f._p + "*"))
    f.close()
    assert not list(r.scan_iter(match=f._p + "*"))


def test_keys_get_a_ttl(r, rf):
    rf.add("https://ttl.com/1")
    assert 0 < r.ttl(rf._keys["seen"]) <= 86_400


def test_concurrent_workers_never_get_the_same_url(r, rf):
    total = 3000
    for i in range(total):
        rf.add(f"https://d{i % 25}.example/page{i}")
    got, lock = [], threading.Lock()

    def worker():
        mine = RedisFrontier(namespace=rf.namespace, client=r)       # a separate "process" sharing the crawl
        while (url := mine.next()) is not None:
            with lock:
                got.append(url)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert len(got) == total and len(set(got)) == total              # nothing lost, nothing duplicated
    assert rf.queue_size() == 0


def test_concurrent_adds_deduplicate_atomically(r, rf):
    urls = [f"https://d{i % 7}.example/p{i}" for i in range(500)]
    wins, lock = [], threading.Lock()

    def worker():
        mine = RedisFrontier(namespace=rf.namespace, client=r)
        n = sum(mine.add(u) for u in urls)                           # every thread tries every URL
        with lock:
            wins.append(n)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert sum(wins) == len(urls)                                    # each URL accepted exactly once overall
    assert rf.seen_count() == rf.queue_size() == len(urls)


# ---------- end to end through the API ----------
@pytest.fixture
def redis_backend(monkeypatch, r):
    monkeypatch.setenv("FRONTIER_BACKEND", "redis")
    monkeypatch.setenv("REDIS_URL", REDIS_URL)
    monkeypatch.setenv("ALLOW_PRIVATE_HOSTS", "true")


def test_crawl_via_redis_frontier_cleans_up(client, site, r, redis_backend):
    before = set(r.scan_iter(match="crawl:*"))
    resp = client.post("/api/v1/crawl", json={"seed_urls": [site + "/"], "max_pages": 10})
    assert resp.status_code == 200
    pages = {p["url"]: p for p in client.get("/api/v1/pages?limit=100").json()}
    assert pages[site + "/a.html"]["crawl_status"] == "success"
    assert pages[site + "/private/x.html"]["crawl_status"] == "skipped"
    assert set(r.scan_iter(match="crawl:*")) == before               # the crawl's keys were removed
    assert client.get("/health").json() == {"status": "ok", "redis": "ok"}


def test_503_when_redis_is_down(client, site, monkeypatch):
    monkeypatch.setenv("FRONTIER_BACKEND", "redis")
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")          # nothing listens on port 1
    monkeypatch.setenv("ALLOW_PRIVATE_HOSTS", "true")
    assert client.post("/api/v1/crawl", json={"seed_urls": [site + "/"], "max_pages": 3}).status_code == 503
    assert client.get("/health").status_code == 503


def test_factory_defaults_to_memory_and_rejects_typos(monkeypatch):
    from crawler.frontier_factory import make_frontier
    monkeypatch.delenv("FRONTIER_BACKEND", raising=False)
    assert isinstance(make_frontier(), Frontier)
    monkeypatch.setenv("FRONTIER_BACKEND", "redsi")
    with pytest.raises(ValueError):
        make_frontier()


# ---------- multi-worker termination ----------
def test_is_finished_waits_for_inflight_work(rf):
    rf.add("https://a.com/1")
    assert not rf.is_finished()                 # queued
    assert rf.next() == "https://a.com/1"
    assert rf.queue_size() == 0 and not rf.is_finished()   # popped but still being worked on
    rf.task_done()
    assert rf.is_finished()


def test_workers_do_not_exit_early_while_others_discover_links(r, rf):
    """One seed, eight workers: seven see an empty queue immediately and must NOT quit,
    because the worker holding the root URL is about to add the rest of the site."""
    import time
    n_nodes = 1500
    node_url = lambda i: f"https://d{i % 12}.example/n{i}"
    rf.add(node_url(0))
    visited, lock, exits = [], threading.Lock(), []

    def worker():
        mine = RedisFrontier(namespace=rf.namespace, client=r)
        while True:
            url = mine.next()
            if url is None:
                if mine.is_finished():
                    break
                time.sleep(0.001)
                continue
            i = int(url.rsplit("/n", 1)[1])
            time.sleep(0.002)                                   # "fetching"
            with lock:
                visited.append(i)
            for child in (2 * i + 1, 2 * i + 2):                # "discovered links": a binary tree
                if child < n_nodes:
                    mine.add(node_url(child))
            mine.mark_crawled(url)
            mine.task_done()                                    # after the links were added
        with lock:
            exits.append(len(visited))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert sorted(visited) == list(range(n_nodes))              # every node exactly once
    assert rf.total_crawled() == n_nodes
    assert all(e == n_nodes for e in exits)                     # nobody quit before the last page
