"""
testsite.py — a synthetic multi-domain website for crawler benchmarks.

Serves D "domains" (one port each, so the frontier sees D distinct netlocs) with P
pages each, linked like a real site: a ring, random same-domain links, cross-domain
links, and some tracking-parameter variants (?utm_source=...) that URL
normalisation must collapse. Every response is delayed by --latency-ms to simulate
network time.

The server counts every request it receives. The crawler's own bookkeeping is never
trusted: duplicates are measured here, from the server's side.

  GET  http://127.0.0.1:<base>/__stats   -> {"requests": {path: n}, "robots": n}
  POST http://127.0.0.1:<base>/__reset   -> clears the counters
"""
import argparse
import json
import random
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

VOCAB = [f"{a}{b}" for a in ("alpha", "beta", "gamma", "delta", "sigma", "omega", "kappa", "theta", "lambda", "zeta")
         for b in ("net", "data", "sync", "core", "grid", "link", "node", "flow", "byte", "scan")]


class Site:
    def __init__(self, domains: int, pages: int, latency: float, base_port: int, seed: int = 7):
        self.domains, self.pages, self.latency, self.base, self.seed = domains, pages, latency, base_port, seed
        self.lock = threading.Lock()
        self.requests: Counter = Counter()
        self.robots = 0

    def origin(self, d: int) -> str:
        return f"http://127.0.0.1:{self.base + 1 + d}"

    def seed_url(self) -> str:
        return f"{self.origin(0)}/p0.html"

    def links(self, d: int, i: int) -> list[str]:
        rng = random.Random(f"{self.seed}-{d}-{i}")
        out = [f"{self.origin(d)}/p{(i + 1) % self.pages}.html"]                       # ring: keeps the domain connected
        if i == 0:
            out.append(f"{self.origin((d + 1) % self.domains)}/p0.html")                # ring across domains
        out += [f"{self.origin(d)}/p{rng.randrange(self.pages)}.html" for _ in range(4)]
        for _ in range(3):
            d2 = rng.randrange(self.domains)
            out.append(f"{self.origin(d2)}/p{rng.randrange(self.pages)}.html")
        out.append(out[2] + "?utm_source=bench")                                        # same page, tracking variant
        out.append(out[3] + "#section")                                                 # same page, fragment variant
        rng.shuffle(out)
        return out

    def html(self, d: int, i: int) -> str:
        rng = random.Random(f"{self.seed}-text-{d}-{i}")
        words = rng.sample(VOCAB, 3)
        body = " ".join(rng.choice(VOCAB) for _ in range(180))
        items = "".join(f'<li><a href="{u}">link</a></li>' for u in self.links(d, i))
        return (f"<html><head><title>Doc {d}-{i}: {' '.join(words)}</title></head>"
                f"<body><h1>{' '.join(words)}</h1><p>{body}</p><ul>{items}</ul></body></html>")

    @property
    def total_pages(self) -> int:
        return self.domains * self.pages


def make_handler(site: Site, control: bool):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _send(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if control and self.path == "/__reset":
                with site.lock:
                    site.requests.clear()
                    site.robots = 0
                return self._send(200, b"{}", "application/json")
            self._send(404, b"")

        def do_GET(self):
            parsed = urlparse(self.path)
            if control and parsed.path == "/__stats":
                with site.lock:
                    body = json.dumps({"requests": dict(site.requests), "robots": site.robots}).encode()
                return self._send(200, body, "application/json")
            if parsed.path == "/robots.txt":
                with site.lock:
                    site.robots += 1
                return self._send(404, b"no robots")
            port = self.server.server_address[1]
            d = port - site.base - 1
            name = parsed.path.lstrip("/")
            if not (0 <= d < site.domains and name.startswith("p") and name.endswith(".html") and name[1:-5].isdigit()):
                return self._send(404, b"not found")
            i = int(name[1:-5])
            if i >= site.pages:
                return self._send(404, b"not found")
            with site.lock:
                site.requests[f"{port}{self.path}"] += 1          # count BEFORE the delay
            time.sleep(site.latency)
            self._send(200, site.html(d, i).encode())

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256

    def handle_error(self, request, client_address):      # a client closing early is normal, not an error
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--domains", type=int, default=10)
    ap.add_argument("--pages", type=int, default=40, help="pages per domain")
    ap.add_argument("--latency-ms", type=float, default=100)
    ap.add_argument("--base-port", type=int, default=9100)
    args = ap.parse_args()
    site = Site(args.domains, args.pages, args.latency_ms / 1000, args.base_port)
    servers = [Server(("127.0.0.1", args.base_port), make_handler(site, True))]       # control port
    servers += [Server(("127.0.0.1", args.base_port + 1 + d), make_handler(site, False)) for d in range(args.domains)]
    for s in servers[1:]:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    print(f"test site up: {args.domains} domains x {args.pages} pages = {site.total_pages}, "
          f"seed {site.seed_url()}", flush=True)
    servers[0].serve_forever()


if __name__ == "__main__":
    main()
