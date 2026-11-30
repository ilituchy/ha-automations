"""The work: making candidates, regenerating one, posting the next in the queue,
and the scheduler that does the first and last on their own.

One background job at a time; the page shows what is running and refreshes
until it ends.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import traceback
from datetime import datetime
from typing import Callable, Dict, Optional

from . import gemini, ha, instagram
from .store import Store

log = logging.getLogger("studio.engine")

DATA = os.environ.get("STUDIO_DATA", os.path.expanduser("~/.local/share/cat_studio"))
OPTIONS = os.environ.get("STUDIO_OPTIONS", os.path.join(DATA, "options.json"))


def load_options() -> Dict:
    try:
        with open(OPTIONS) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


class Engine:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.lock = threading.Lock()
        self.job: Optional[str] = None
        self.started: Optional[float] = None
        self.error: Optional[str] = None
        self.note: Optional[str] = None

    # -- job runner ----------------------------------------------------------

    def start(self, label: str, fn: Callable[[], Optional[str]]) -> bool:
        with self.lock:
            if self.job:
                log.info("%s requested while %s is running; ignored", label, self.job)
                return False
            self.job, self.started, self.error = label, time.time(), None
        threading.Thread(target=self._run, args=(label, fn), daemon=True).start()
        return True

    def _run(self, label: str, fn) -> None:
        try:
            self.note = fn()
        except (gemini.GeminiError, instagram.PostError) as e:
            self.error = str(e)
            log.warning("%s failed: %s", label, e)
        except Exception as e:  # noqa: BLE001 -- shown on the page, trace in the log
            self.error = "%s failed: %s: %s" % (label, type(e).__name__, e)
            log.error("%s failed:\n%s", label, traceback.format_exc())
        finally:
            with self.lock:
                self.job = None
            self.sync_sensor()

    def sync_sensor(self) -> None:
        opts = load_options()
        slots = ha.upcoming_slots(ha.parse_times(opts.get("post_times")), datetime.now(), 1)
        ha.publish_state(self.store.snapshot(), slots[0] if slots else None)

    # -- generate --------------------------------------------------------------

    def generate(self, n: Optional[int] = None, notify: bool = False) -> Optional[str]:
        opts = load_options()
        key = (opts.get("gemini_api_key") or "").strip()
        if not key:
            raise gemini.GeminiError("Set your Gemini API key in the app's Configuration tab")
        refs = self.store.ref_bytes()
        if not refs:
            raise gemini.GeminiError("Add reference photos of your cat below first")
        n = n or int(opts.get("candidates_per_day") or 2)
        every = int(opts.get("golden_hour_every") or 3)
        made = self.store.data["made"]
        lights = [gemini.pick_lighting(made + i, every) for i in range(n)]
        name = (opts.get("cat_name") or "").strip()
        ideas = gemini.ideas(key, opts.get("text_model") or "gemini-flash-latest", name, n,
                             [l for l, _ in lights], self.store.data["scenes"], datetime.now())
        done, errors = 0, []
        for idea, (light, golden) in zip(ideas, lights):
            try:
                raw = gemini.render(key, opts.get("image_model") or "gemini-3.1-flash-image", name,
                                    opts.get("cat_description") or "", idea["scene"], light, refs)
            except gemini.GeminiError as e:
                errors.append(str(e))
                continue
            post = self.store.new_post(idea["scene"], light, golden, idea["caption"], idea["hashtags"])
            self.store.write_image(post["id"], raw)
            self.store.add_candidate(post)
            done += 1
            log.info("candidate %s made (golden=%s)", post["id"], golden)
        if not done:
            raise gemini.GeminiError(errors[0] if errors else "No images were made")
        if notify:
            ha.notify(opts.get("notify_service"), "New %s photos to review" % (name or "cat"),
                      "%d new %s ready. Tap to add them to the queue." % (done, "photo is" if done == 1 else "photos are"))
        msg = "Made %d new photo%s" % (done, "" if done == 1 else "s")
        if errors:
            msg += " (%d failed: %s)" % (len(errors), errors[0])
        return msg

    def regenerate(self, pid: str) -> Optional[str]:
        opts = load_options()
        name, _, post = self.store.find(pid)
        if name != "candidates":
            return None
        raw = gemini.render((opts.get("gemini_api_key") or "").strip(),
                            opts.get("image_model") or "gemini-3.1-flash-image",
                            (opts.get("cat_name") or "").strip(), opts.get("cat_description") or "",
                            post["scene"], post["lighting"], self.store.ref_bytes())
        self.store.write_image(pid, raw)
        with self.store.lock:
            post["regenerated"] = time.time()
            self.store.save()
        return "New take ready"

    # -- post ------------------------------------------------------------------

    def post_next(self, why: str) -> Optional[str]:
        opts = load_options()
        snap = self.store.snapshot()
        if not snap["queue"]:
            if why != "manual":
                ha.notify(opts.get("notify_service"), "Cat Studio: queue is empty",
                          "Nothing posted at %s. Approve a photo to fill the queue." % ha.clock(datetime.now()))
            return "The queue is empty"
        post = snap["queue"][0]
        caption = post["caption"].strip()
        if post.get("hashtags"):
            caption += "\n.\n.\n" + " ".join("#" + t for t in post["hashtags"])
        with open(self.store.image_path(post["id"]), "rb") as f:
            jpeg = f.read()
        try:
            mid, link, url = instagram.publish(DATA, opts, post["id"], jpeg, caption)
        except instagram.PostError as e:
            self.store.mark_error(post["id"], str(e))
            ha.notify(opts.get("notify_service"), "Cat Studio: post failed", str(e))
            raise
        self.store.mark_posted(post["id"], mid, link, url)
        ha.notify(opts.get("notify_service"), "Posted to Instagram", post["caption"][:120] or "New post is up")
        return "Posted" + (": " + link if link else "")

    # -- schedule --------------------------------------------------------------

    def run_scheduler(self) -> None:
        state_path = os.path.join(DATA, "schedule_state.json")
        try:
            with open(state_path) as f:
                fired = set(json.load(f))
        except (OSError, ValueError):
            fired = set()

        def save():
            with open(state_path + ".tmp", "w") as f:
                json.dump(sorted(fired)[-60:], f)
            os.replace(state_path + ".tmp", state_path)

        last_refresh = 0.0
        while True:
            try:
                opts = load_options()
                now = datetime.now()
                for k in ha.due(ha.parse_times([opts.get("generate_time") or "06:00"]), now, fired, "gen"):
                    fired.add(k)
                    save()
                    log.info("scheduled %s", k)
                    # If a job is running, wait for it rather than skip the day.
                    while not self.start("Making today's photos", lambda: self.generate(notify=True)):
                        time.sleep(20)
                if opts.get("posting_enabled"):
                    for k in ha.due(ha.parse_times(opts.get("post_times")), now, fired, "post"):
                        fired.add(k)
                        save()
                        log.info("scheduled %s", k)
                        while not self.start("Posting", lambda: self.post_next("scheduled")):
                            time.sleep(20)
                    if time.time() - last_refresh > 7 * 86400 and instagram.token(DATA, opts):
                        last_refresh = time.time()
                        try:
                            instagram.refresh(DATA, opts)
                        except instagram.PostError as e:
                            log.warning("token refresh failed: %s", e)
                if now.minute % 10 == 0 and now.second < 30:
                    self.sync_sensor()
            except Exception:  # noqa: BLE001 -- the loop must survive
                log.exception("scheduler tick failed")
            time.sleep(30)
