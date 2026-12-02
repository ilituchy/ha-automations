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
of the cat are ``refs/*.jpg``, uploaded from the page; they only matter for
AI-generated scenes. Your own photos, the default source of posts, are the
library in ``library/``.
"""

from __future__ import annotations

import io
import json
import os
import random
import re
import secrets
import shutil
import threading
import time
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageFilter, ImageOps, ImageStat

LISTS = ("candidates", "queue", "posted")
ID_RE = re.compile(r"^[a-z0-9]{10}$")
REF_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}\.jpg$")
POST_SIZE = (1080, 1350)  # Instagram's 4:5 portrait at full width
THUMB_W = 600
MAX_SCENES = 200
MAX_POSTED = 120
LIB_MAX = 2048
DUP_BITS = 5


class Store:
    def __init__(self, root: str) -> None:
        self.root = root
        self.path = os.path.join(root, "studio.json")
        self.images = os.path.join(root, "images")
        self.refs = os.path.join(root, "refs")
        self.library = os.path.join(root, "library")
        self.lib_index = os.path.join(self.library, "library.json")
        for d in (self.images, self.refs, self.library):
            os.makedirs(d, exist_ok=True)
        self.lock = threading.RLock()
        self.data = self._load()
        self.lib = self._lib_load()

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

    def image_path(self, pid: str, thumb: bool = False, variant: str = "") -> str:
        """``variant`` "" is what gets posted; "o" (your original) and "e" (the
        edit) are kept beside it for photo posts so you can switch."""
        return os.path.join(self.images, pid + (("_" + variant) if variant else "") + ("_t" if thumb else "") + ".jpg")

    def write_image(self, pid: str, raw: bytes, variant: str = "") -> None:
        """Save an image as the 4:5 post JPEG plus a thumbnail."""
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        full = ImageOps.fit(im, POST_SIZE, Image.LANCZOS, centering=(0.5, 0.45))
        full.save(self.image_path(pid, False, variant), "JPEG", quality=92, optimize=True)
        h = int(THUMB_W * POST_SIZE[1] / POST_SIZE[0])
        full.resize((THUMB_W, h), Image.LANCZOS).save(self.image_path(pid, True, variant), "JPEG", quality=82)

    def use_variant(self, pid: str, variant: str) -> bool:
        """Make the original ("o") or the edit ("e") the image that posts."""
        name, _, p = self.find(pid)
        if name not in ("candidates", "queue") or variant not in ("o", "e"):
            return False
        if not os.path.exists(self.image_path(pid, False, variant)):
            return False
        for t in (False, True):
            shutil.copyfile(self.image_path(pid, t, variant), self.image_path(pid, t))
        with self.lock:
            p["variant"] = variant
            p["regenerated"] = time.time()  # busts the page's image cache
            self.save()
        return True

    def drop_images(self, pid: str) -> None:
        for v in ("", "o", "e"):
            for t in (False, True):
                try:
                    os.remove(self.image_path(pid, t, v))
                except OSError:
                    pass

    # -- photo library -------------------------------------------------------
    #
    # Your own photos of the cat, the default source of posts. Each upload is
    # downscaled, checked against the library for near-duplicates (a dHash
    # within DUP_BITS bits: burst shots of the same moment), and scored for
    # sharpness so blurry frames are never picked.

    def _lib_load(self) -> Dict:
        try:
            with open(self.lib_index) as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        d.setdefault("photos", [])
        return d

    def _lib_save(self) -> None:
        tmp = self.lib_index + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.lib, f)
        os.replace(tmp, self.lib_index)

    def lib_path(self, lid: str, thumb: bool = False) -> str:
        return os.path.join(self.library, lid + ("_t" if thumb else "") + ".jpg")

    @staticmethod
    def _dhash(im: Image.Image) -> int:
        g = im.convert("L").resize((9, 8), Image.LANCZOS)
        px = list(g.getdata())
        bits = 0
        for row in range(8):
            for col in range(8):
                bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
        return bits

    @staticmethod
    def _sharpness(im: Image.Image) -> float:
        g = im.convert("L")
        g.thumbnail((640, 640))
        return float(ImageStat.Stat(g.filter(ImageFilter.FIND_EDGES)).var[0])

    def add_library(self, raw: bytes) -> Tuple[Optional[str], str]:
        """(id, "added") or (None, why it was skipped)."""
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
        if min(im.size) < 600:
            return None, "too small"
        im.thumbnail((LIB_MAX, LIB_MAX), Image.LANCZOS)
        h = self._dhash(im)
        sharp = self._sharpness(im)
        with self.lock:
            for p in self.lib["photos"]:
                if bin(p["hash"] ^ h).count("1") <= DUP_BITS:
                    return None, "duplicate"
            lid = secrets.token_hex(5)
            im.save(self.lib_path(lid), "JPEG", quality=92)
            t = im.copy()
            t.thumbnail((360, 360))
            t.save(self.lib_path(lid, True), "JPEG", quality=80)
            self.lib["photos"].append({"id": lid, "added": time.time(), "used": None, "hash": h,
                                       "sharp": round(sharp, 1), "w": im.size[0], "h": im.size[1]})
            self._lib_save()
        return lid, "added"

    def lib_stats(self) -> Dict:
        with self.lock:
            ph = self.lib["photos"]
            return {"total": len(ph), "unused": sum(1 for p in ph if not p["used"]),
                    "recent": [p["id"] for p in sorted(ph, key=lambda p: -p["added"])[:24]]}

    def lib_pick(self, n: int) -> List[str]:
        """Up to ``n`` unused photos, weighted toward sharper ones, never
        repeating one already picked. The blurriest fifth is left out unless
        nothing else remains."""
        with self.lock:
            free = [p for p in self.lib["photos"] if not p["used"]]
        if not free:
            return []
        ranked = sorted(free, key=lambda p: p["sharp"])
        cut = len(ranked) // 5
        pool = ranked[cut:] or ranked
        picks = []
        while pool and len(picks) < n:
            weights = [max(p["sharp"], 1.0) ** 0.5 for p in pool]
            p = random.choices(pool, weights=weights)[0]
            pool.remove(p)
            picks.append(p["id"])
        return picks

    def lib_mark_used(self, lid: str) -> None:
        with self.lock:
            for p in self.lib["photos"]:
                if p["id"] == lid:
                    p["used"] = time.time()
            self._lib_save()

    def lib_post_crop(self, lid: str) -> bytes:
        """The library photo cropped to Instagram's 4:5, as JPEG bytes."""
        im = Image.open(self.lib_path(lid)).convert("RGB")
        w, h = im.size
        target = POST_SIZE[0] / POST_SIZE[1]
        if w / h > target:      # too wide: trim the sides
            nw = int(h * target)
            im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
        elif w / h < target:    # too tall: trim mostly from the bottom, keep heads
            nh = int(w / target)
            top = int((h - nh) * 0.35)
            im = im.crop((0, top, w, top + nh))
        im = im.resize(POST_SIZE, Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=93)
        return buf.getvalue()

    # -- posts -------------------------------------------------------------

    def new_post(self, scene: str, lighting: str, golden: bool, caption: str, hashtags: List[str],
                 source: str = "ai", photo_id: Optional[str] = None) -> Dict:
        return {
            "id": secrets.token_hex(5),
            "source": source,          # "photo" (your photo, edited) or "ai" (generated scene)
            "photo_id": photo_id,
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
