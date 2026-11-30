"""Posts, the queue and their images, kept in ``/data``.

One JSON file holds every post in one of three lists:

* ``candidates`` -- made by the generator, waiting for a decision;
* ``queue``      -- approved, in posting order;
* ``posted``     -- published (newest first), kept for the history strip.

Removed candidates are deleted outright, image and all. ``scenes`` remembers
recent scene ideas so the generator does not repeat itself, and ``made``
counts images ever made, which drives the golden-hour rotation.

Images live next to it as ``images/<id>.jpg`` (1080x1350, what Instagram
gets) and ``images/<id>_t.jpg`` (a thumbnail for the page). Reference photos
of the cat are ``refs/*.jpg``, uploaded from the page.
"""

from __future__ import annotations

import io
import json
import os
import re
import secrets
import threading
import time
from typing import Dict, List, Optional

from PIL import Image, ImageOps

LISTS = ("candidates", "queue", "posted")
ID_RE = re.compile(r"^[a-z0-9]{10}$")
REF_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}\.jpg$")
POST_SIZE = (1080, 1350)  # Instagram's 4:5 portrait at full width
THUMB_W = 600
MAX_SCENES = 200
MAX_POSTED = 120


class Store:
    def __init__(self, root: str) -> None:
        self.root = root
        self.path = os.path.join(root, "studio.json")
        self.images = os.path.join(root, "images")
        self.refs = os.path.join(root, "refs")
        os.makedirs(self.images, exist_ok=True)
        os.makedirs(self.refs, exist_ok=True)
        self.lock = threading.RLock()
        self.data = self._load()

    # -- persistence -------------------------------------------------------

    def _load(self) -> Dict:
        try:
            with open(self.path) as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        for k in LISTS:
            d.setdefault(k, [])
        d.setdefault("scenes", [])
        d.setdefault("made", 0)
        return d

    def save(self) -> None:
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.data, f, indent=1)
            os.replace(tmp, self.path)

    # -- lookups -----------------------------------------------------------

    def find(self, pid: str):
        """(list name, index, post) or (None, -1, None)."""
        with self.lock:
            for name in LISTS:
                for i, p in enumerate(self.data[name]):
                    if p["id"] == pid:
                        return name, i, p
        return None, -1, None

    def snapshot(self) -> Dict:
        with self.lock:
            return json.loads(json.dumps(self.data))

    # -- images ------------------------------------------------------------

    def image_path(self, pid: str, thumb: bool = False) -> str:
        return os.path.join(self.images, pid + ("_t" if thumb else "") + ".jpg")

    def write_image(self, pid: str, raw: bytes) -> None:
        """Save a generated image as the 4:5 post JPEG plus a thumbnail."""
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        full = ImageOps.fit(im, POST_SIZE, Image.LANCZOS, centering=(0.5, 0.45))
        full.save(self.image_path(pid), "JPEG", quality=92, optimize=True)
        h = int(THUMB_W * POST_SIZE[1] / POST_SIZE[0])
        full.resize((THUMB_W, h), Image.LANCZOS).save(self.image_path(pid, True), "JPEG", quality=82)

    def drop_images(self, pid: str) -> None:
        for t in (False, True):
            try:
                os.remove(self.image_path(pid, t))
            except OSError:
                pass

    # -- posts -------------------------------------------------------------

    def new_post(self, scene: str, lighting: str, golden: bool, caption: str, hashtags: List[str]) -> Dict:
        return {
            "id": secrets.token_hex(5),
            "scene": scene,
            "lighting": lighting,
            "golden": golden,
            "caption": caption,
            "hashtags": hashtags,
            "created": time.time(),
        }

    def add_candidate(self, post: Dict) -> None:
        with self.lock:
            self.data["candidates"].append(post)
            self.data["scenes"] = (self.data["scenes"] + [post["scene"]])[-MAX_SCENES:]
            self.data["made"] += 1
            self.save()

    def approve(self, pid: str) -> bool:
        with self.lock:
            name, i, p = self.find(pid)
            if name != "candidates":
                return False
            self.data["candidates"].pop(i)
            p["approved"] = time.time()
            self.data["queue"].append(p)
            self.save()
            return True

    def unqueue(self, pid: str) -> bool:
        """Back from the queue to the candidates, so a removal is never final by accident."""
        with self.lock:
            name, i, p = self.find(pid)
            if name != "queue":
                return False
            self.data["queue"].pop(i)
            p.pop("approved", None)
            self.data["candidates"].append(p)
            self.save()
            return True

    def remove(self, pid: str) -> bool:
        with self.lock:
            name, i, p = self.find(pid)
            if name != "candidates":
                return False
            self.data["candidates"].pop(i)
            self.save()
        self.drop_images(pid)
        return True

    def move(self, pid: str, delta: int) -> bool:
        with self.lock:
            name, i, p = self.find(pid)
            q = self.data["queue"]
            j = i + delta
            if name != "queue" or not 0 <= j < len(q):
                return False
            q[i], q[j] = q[j], q[i]
            self.save()
            return True

    def set_caption(self, pid: str, caption: str, hashtags: List[str]) -> bool:
        with self.lock:
            name, i, p = self.find(pid)
            if name not in ("candidates", "queue"):
                return False
            p["caption"] = caption
            p["hashtags"] = hashtags
            self.save()
            return True

    def mark_posted(self, pid: str, media_id: str, permalink: Optional[str], image_url: str) -> None:
        with self.lock:
            name, i, p = self.find(pid)
            if name != "queue":
                return
            self.data["queue"].pop(i)
            p.update(posted=time.time(), media_id=media_id, permalink=permalink, image_url=image_url)
            p.pop("error", None)
            self.data["posted"].insert(0, p)
            for old in self.data["posted"][MAX_POSTED:]:
                self.drop_images(old["id"])
            del self.data["posted"][MAX_POSTED:]
            self.save()

    def mark_error(self, pid: str, msg: str) -> None:
        with self.lock:
            name, i, p = self.find(pid)
            if p is not None:
                p["error"] = msg
                self.save()

    # -- reference photos --------------------------------------------------

    def ref_names(self) -> List[str]:
        try:
            return sorted(n for n in os.listdir(self.refs) if REF_RE.match(n))
        except OSError:
            return []

    def add_ref(self, raw: bytes) -> str:
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
        im.thumbnail((1280, 1280), Image.LANCZOS)
        name = "ref-%s.jpg" % secrets.token_hex(4)
        im.save(os.path.join(self.refs, name), "JPEG", quality=90)
        return name

    def drop_ref(self, name: str) -> bool:
        if not REF_RE.match(name):
            return False
        try:
            os.remove(os.path.join(self.refs, name))
            return True
        except OSError:
            return False

    def ref_bytes(self) -> List[bytes]:
        out = []
        for n in self.ref_names():
            with open(os.path.join(self.refs, n), "rb") as f:
                out.append(f.read())
        return out
