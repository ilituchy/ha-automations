"""Home Assistant side: phone notifications, the queue sensor, and the clock.

Calls go through the Supervisor's Core proxy with ``SUPERVISOR_TOKEN``
(``homeassistant_api: true``). The notification tap opens ``/<own slug>``,
the ingress panel route; ``/hassio/ingress/<slug>`` silently lands on the home
dashboard in the companion app (learned in dynasty_advisor/notify.py).
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.request
from datetime import datetime, timedelta
from typing import Dict, List, Optional

log = logging.getLogger("studio.ha")

SUPERVISOR = "http://supervisor"
TIME_RE = re.compile(r"^\s*([01]?\d|2[0-3]):([0-5]\d)\s*$")
#: A slot missed by up to this much (restart, busy Green) still fires.
GRACE = timedelta(minutes=20)


def _request(method: str, url: str, body: Optional[dict] = None, timeout: float = 15.0):
    tok = os.environ.get("SUPERVISOR_TOKEN")
    if not tok:
        raise RuntimeError("no SUPERVISOR_TOKEN (not running as a Home Assistant app)")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + tok, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None


_LINK: List[Optional[str]] = []


def deep_link() -> Optional[str]:
    if _LINK:
        return _LINK[0]
    link = None
    try:
        slug = ((_request("GET", SUPERVISOR + "/addons/self/info") or {}).get("data") or {}).get("slug")
        link = "/" + slug if slug else None
    except Exception as e:  # noqa: BLE001
        log.warning("could not resolve own slug for the notification link: %s", e)
    _LINK.append(link)
    return link


def notify(service: str, title: str, message: str) -> None:
    service = (service or "").split(".", 1)[-1].strip()
    if not service:
        log.info("no notify_service set; not sending %r", title)
        return
    if not re.match(r"^[a-z0-9_]+$", service):
        log.warning("bad notify service name %r", service)
        return
    data = {"tag": "cat-studio", "group": "cat-studio"}
    link = deep_link()
    if link:
        data["url"] = link
        data["clickAction"] = link
    log.info("notify.%s: %r", service, title)
    try:
        _request("POST", SUPERVISOR + "/core/api/services/notify/" + service,
                 {"title": title, "message": message, "data": data})
    except Exception as e:  # noqa: BLE001 -- a missed notification must not break a run
        log.error("notification failed: %s", e)


def publish_state(snap: Dict, next_slot: Optional[datetime]) -> None:
    """``sensor.cat_studio_queue``: queued post count, for dashboards and automations."""
    q = snap["queue"]
    attrs = {
        "friendly_name": "Cat Studio queue",
        "icon": "mdi:cat",
        "unit_of_measurement": "posts",
        "awaiting_review": len(snap["candidates"]),
        "posted_total": len(snap["posted"]),
        "next_post_at": next_slot.isoformat() if (next_slot and q) else None,
        "next_caption": q[0]["caption"] if q else None,
        "last_posted_at": (datetime.fromtimestamp(snap["posted"][0]["posted"]).isoformat()
                           if snap["posted"] else None),
        "last_permalink": snap["posted"][0].get("permalink") if snap["posted"] else None,
    }
    try:
        _request("POST", SUPERVISOR + "/core/api/states/sensor.cat_studio_queue",
                 {"state": len(q), "attributes": attrs})
    except Exception as e:  # noqa: BLE001
        log.debug("could not publish sensor state: %s", e)


# -- clock ---------------------------------------------------------------------

def parse_times(entries) -> List[tuple]:
    out = []
    for e in entries or ():
        m = TIME_RE.match(str(e))
        if m:
            out.append((int(m.group(1)), int(m.group(2))))
        else:
            log.warning("ignoring time %r (expected HH:MM)", e)
    return sorted(set(out))


def upcoming_slots(times: List[tuple], now: datetime, count: int) -> List[datetime]:
    """The next ``count`` posting slots strictly after ``now``."""
    out: List[datetime] = []
    if not times:
        return out
    day = now.replace(second=0, microsecond=0)
    while len(out) < count:
        for hh, mm in times:
            t = day.replace(hour=hh, minute=mm)
            if t > now:
                out.append(t)
                if len(out) == count:
                    break
        day = (day + timedelta(days=1)).replace(hour=0, minute=0)
    return out


def due(times: List[tuple], now: datetime, fired: set, prefix: str) -> List[str]:
    """Keys for slots whose time passed within GRACE and that have not fired."""
    keys = []
    for hh, mm in times:
        occ = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if occ > now:
            occ -= timedelta(days=1)
        if now - occ > GRACE:
            continue
        key = "%s@%s" % (prefix, occ.strftime("%Y-%m-%d %H:%M"))
        if key not in fired:
            keys.append(key)
    return keys


def clock(dt: datetime) -> str:
    # No "%-I": glibc-only, and the add-on runs on musl.
    return "%d:%02d %s" % (dt.hour % 12 or 12, dt.minute, "AM" if dt.hour < 12 else "PM")


def when(dt: datetime, now: datetime) -> str:
    d = (dt.date() - now.date()).days
    day = "Today" if d == 0 else "Tomorrow" if d == 1 else "%s %s %d" % (dt.strftime("%a"), dt.strftime("%b"), dt.day)
    return "%s %s" % (day, clock(dt))
