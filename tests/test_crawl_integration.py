"""End to end: local site -> POST /api/v1/crawl -> DB -> search."""
from fastapi.testclient import TestClient

from crawler.fetcher import MAX_BYTES, fetch_page
from crawler.robots import RobotsCache
from crawler.security import is_safe_url


def test_private_seed_rejected_by_default(client, site, monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_HOSTS", raising=False)
    r = client.post("/api/v1/crawl", json={"seed_urls": [site + "/"], "max_pages": 5})
    assert r.status_code == 400
    for bad in ["http://169.254.169.254/latest/meta-data", "http://localhost:5432/", "http://[::1]/"]:
        assert not is_safe_url(bad)


def test_fetch_caps_body_size(site, monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_HOSTS", "true")
    status, body = fetch_page(site + "/huge.html")
    assert status == 200 and len(body) <= MAX_BYTES


def test_robots_cache(site, monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_HOSTS", "true")
    robots = RobotsCache()
    assert robots.allowed(site + "/a.html") and not robots.allowed(site + "/private/x.html")


def test_crawl_then_search(client, site, monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_HOSTS", "true")
    assert client.get("/api/v1/crawl").status_code in (404, 405)      # broken duplicate route is gone

    r = client.post("/api/v1/crawl", json={"seed_urls": [site + "/"], "max_pages": 10})
    assert r.status_code == 200                                         # TestClient runs the background task

    pages = {p["url"]: p for p in client.get("/api/v1/pages?limit=100").json()}
    assert pages[site + "/"]["crawl_status"] == "success"
    assert pages[site + "/a.html"]["crawl_status"] == "success"
    assert pages[site + "/private/x.html"]["crawl_status"] == "skipped"   # robots.txt
    assert site + "/big.bin" not in pages                                # binary link never even requested
    assert pages[site + "/missing"]["crawl_status"] == "failed"
    assert not any("utm_source" in u for u in pages)                     # tracking param normalised away

    hit = client.get("/api/v1/search?q=raft consensus").json()
    assert hit["total"] == 1 and hit["results"][0]["url"] == site + "/a.html"
    assert hit["results"][0]["id"] == pages[site + "/a.html"]["id"]
    assert client.get("/api/v1/search?q=hidden").json()["total"] == 0      # robots-blocked page never indexed
    assert client.get("/api/v1/search/stats").json()["documents"] == 2


def test_index_survives_restart(site):
    from api.main import app
    from search.indexer import index
    index.replace_with(type(index)())                                    # wipe memory, like a fresh process
    assert index.stats()["documents"] == 0
    with TestClient(app) as c:                                           # startup rebuilds from the database
        assert c.get("/api/v1/search?q=raft").json()["total"] == 1


def test_ui_and_static_path(client):
    r = client.get("/ui")
    assert r.status_code == 200 and "Crawlwise" in r.text
    assert client.get("/", follow_redirects=False).status_code in (302, 307)
