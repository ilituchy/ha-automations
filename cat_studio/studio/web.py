"""HTTP server for the ingress page. ``python3 -m studio.web``.

Only the ingress proxy (172.30.32.2) may connect when STUDIO_INGRESS_ONLY=1.
Actions are form POSTs answered with a relative 303 so they stay inside the
ingress prefix.
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import instagram, page
from .engine import DATA, Engine, load_options
from .store import ID_RE, REF_RE, Store

log = logging.getLogger("studio.web")

INGRESS_ONLY = os.environ.get("STUDIO_INGRESS_ONLY") == "1"
INGRESS_PROXY = {"172.30.32.2"}
MAX_UPLOAD = 25 * 1024 * 1024

STORE = Store(DATA)
ENGINE = Engine(STORE)


def parse_tags(s: str):
    return [t.lstrip("#") for t in s.replace(",", " ").split() if t.lstrip("#")][:20]


class Handler(BaseHTTPRequestHandler):
    server_version = "CatStudio/0.1"

    def log_message(self, fmt, *args):
        log.debug("%s %s", self.client_address[0], fmt % args)

    def _allowed(self) -> bool:
        if INGRESS_ONLY and self.client_address[0] not in INGRESS_PROXY:
            self.send_error(403)
            return False
        return True

    def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: str) -> None:
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return self.send_error(404)
        self._send(200, data, "image/jpeg", "private, max-age=86400")

    def _back(self, anchor: str = "") -> None:
        self.send_response(303)
        self.send_header("Location", "./" + anchor)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self._allowed():
            return
        p = urlparse(self.path).path
        last = p.rstrip("/").rsplit("/", 1)[-1] if p.rstrip("/") else ""
        if "/img/" in p or p.startswith("img/"):
            stem = last[:-4] if last.endswith(".jpg") else ""
            thumb = stem.endswith("_t")
            stem = stem[:-2] if thumb else stem
            variant = ""
            if stem[-2:] in ("_o", "_e"):
                stem, variant = stem[:-2], stem[-1]
            if not ID_RE.match(stem):
                return self.send_error(404)
            return self._file(STORE.image_path(stem, thumb, variant))
        if "/lib/" in p or p.startswith("lib/"):
            stem = last[:-6] if last.endswith("_t.jpg") else ""
            if not ID_RE.match(stem):
                return self.send_error(404)
            return self._file(STORE.lib_path(stem, True))
        if "/ref/" in p or p.startswith("ref/"):
            if not REF_RE.match(last):
                return self.send_error(404)
            return self._file(os.path.join(STORE.refs, last))
        if last == "health":
            return self._send(200, b"ok", "text/plain")
        if last not in ("", "index.html"):
            return self.send_error(404)
        opts = load_options()
        ig_ok, ig_msg = instagram.check(DATA, opts)
        e = ENGINE
        body = page.render(STORE.snapshot(), STORE.ref_names(), STORE.lib_stats(), opts, e.job, e.started, e.error, e.note,
                           ig_ok, ig_msg, datetime.now())
        self._send(200, body.encode(), "text/html; charset=utf-8")

    def do_PUT(self):
        """Photo upload, the raw image as the body: ``library`` for your
        photos, ``refs`` for AI-scene reference photos."""
        if not self._allowed():
            return
        path = urlparse(self.path).path.rstrip("/")
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= MAX_UPLOAD:
            return self._send(413, b"Photo too large (25 MB max)", "text/plain")
        if path.endswith("library"):
            try:
                lid, why = STORE.add_library(self.rfile.read(n))
            except Exception as e:  # noqa: BLE001 -- PIL raises several types for bad input
                log.warning("library upload rejected: %s", e)
                return self._send(400, b"That file isn't an image I can read (HEIC: export as JPEG)", "text/plain")
            if not lid:
                return self._send(409 if why == "duplicate" else 422, why.encode(), "text/plain")
            return self._send(200, lid.encode(), "text/plain")
        if not path.endswith("refs"):
            return self.send_error(404)
        try:
            name = STORE.add_ref(self.rfile.read(n))
        except Exception as e:  # noqa: BLE001 -- PIL raises several types for bad input
            log.warning("reference upload rejected: %s", e)
            return self._send(400, b"That file isn't an image I can read (HEIC: export as JPEG)", "text/plain")
        log.info("reference photo added: %s", name)
        self._send(200, name.encode(), "text/plain")

    def do_POST(self):
        if not self._allowed():
            return
        if not urlparse(self.path).path.rstrip("/").endswith("act"):
            return self.send_error(404)
        n = min(int(self.headers.get("Content-Length") or 0), 64 * 1024)
        f = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode("utf-8", "replace"), keep_blank_values=True).items()}
        op, pid = f.get("op", ""), f.get("id", "")
        e = ENGINE
        if pid and not ID_RE.match(pid):
            return self.send_error(400)
        if "caption" in f and pid:
            STORE.set_caption(pid, f["caption"].strip()[:2000], parse_tags(f.get("tags", "")))
        anchor = ""
        if op == "approve":
            STORE.approve(pid)
            e.note, e.error, anchor = "Added to the queue", None, "#review"
        elif op == "remove":
            STORE.remove(pid)
            e.note, e.error, anchor = None, None, "#review"
        elif op == "regen":
            e.start("Making a new take", lambda: e.regenerate(pid))
            anchor = "#review"
        elif op in ("up", "down"):
            STORE.move(pid, -1 if op == "up" else 1)
            anchor = "#queue"
        elif op == "unqueue":
            STORE.unqueue(pid)
            e.note, e.error, anchor = "Moved back to review", None, "#queue"
        elif op == "generate":
            e.start("Making new photos", lambda: e.generate())
        elif op == "postnow":
            e.start("Posting", lambda: e.post_next("manual"))
        elif op in ("variant_o", "variant_e"):
            STORE.use_variant(pid, op[-1])
            e.note, e.error, anchor = None, None, "#review"
        elif op == "delref":
            STORE.drop_ref(f.get("ref", ""))
        threading.Thread(target=e.sync_sensor, daemon=True).start()
        self._back(anchor)


def main() -> None:
    logging.basicConfig(level=os.environ.get("STUDIO_LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    port = int(os.environ.get("STUDIO_PORT", "8099"))
    host = os.environ.get("STUDIO_HOST", "0.0.0.0" if INGRESS_ONLY else "127.0.0.1")
    log.info("cat studio on %s:%d (ingress only: %s, data: %s)", host, port, INGRESS_ONLY, DATA)
    if os.environ.get("STUDIO_SCHEDULE", "1") == "1":
        threading.Thread(target=ENGINE.run_scheduler, daemon=True, name="scheduler").start()
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
