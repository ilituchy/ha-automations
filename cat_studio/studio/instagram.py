"""Publishing to Instagram through the official Instagram API (Instagram Login).

Flow for one image post:

1. Push the JPEG to a public GitHub repo; Instagram fetches media from a URL
   and the Green has no public address of its own.
2. ``POST /{ig-user-id}/media`` with ``image_url`` + ``caption`` -> container id.
3. Poll the container until ``status_code`` is ``FINISHED``.
4. ``POST /{ig-user-id}/media_publish`` with ``creation_id`` -> media id.
5. Read the media's ``permalink`` for the history strip.

Long-lived Instagram tokens last 60 days and can be refreshed once they are a
day old; ``refresh`` is called weekly and the new token is kept in
``/data/ig_token.json``, which wins over the one in the options.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Optional, Tuple

log = logging.getLogger("studio.instagram")

IG_GRAPH = "https://graph.instagram.com/v23.0"
FB_GRAPH = "https://graph.facebook.com/v23.0"


def graph_for(tok: str) -> str:
    """Instagram-Login tokens ("IG...") use graph.instagram.com. Tokens from
    Facebook Login for Business, including the never-expiring system-user
    tokens Meta now issues to new apps ("EAA..."), use graph.facebook.com."""
    return IG_GRAPH if tok.startswith("IG") else FB_GRAPH


class PostError(RuntimeError):
    pass


def _req(method: str, url: str, params: Optional[Dict] = None, body: Optional[bytes] = None,
         headers: Optional[Dict] = None, timeout: float = 60.0) -> Dict:
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        try:
            j = json.loads(detail)
            detail = (j.get("error") or {}).get("message") or j.get("message") or detail
        except ValueError:
            pass
        host = urllib.parse.urlparse(url).netloc
        raise PostError("%s returned HTTP %d: %s" % (host, e.code, str(detail)[:300]))
    except urllib.error.URLError as e:
        raise PostError("Could not reach %s: %s" % (urllib.parse.urlparse(url).netloc, e.reason))


# -- token -------------------------------------------------------------------

def token(data_dir: str, opts: Dict) -> str:
    try:
        with open(os.path.join(data_dir, "ig_token.json")) as f:
            saved = json.load(f)
        if saved.get("source") == (opts.get("instagram_access_token") or "")[-8:]:
            return saved["token"]
    except (OSError, ValueError, KeyError):
        pass
    return (opts.get("instagram_access_token") or "").strip()


def refresh(data_dir: str, opts: Dict) -> bool:
    tok = token(data_dir, opts)
    if not tok or not tok.startswith("IG"):
        return False  # system-user tokens never expire; nothing to refresh
    j = _req("GET", "https://graph.instagram.com/refresh_access_token",
             {"grant_type": "ig_refresh_token", "access_token": tok})
    new = j.get("access_token")
    if not new:
        return False
    path = os.path.join(data_dir, "ig_token.json")
    with open(path + ".tmp", "w") as f:
        # "source" ties the refreshed token to the one in the options, so pasting
        # a new token into the options replaces it instead of being shadowed.
        json.dump({"token": new, "refreshed": time.time(), "expires_in": j.get("expires_in"),
                   "source": (opts.get("instagram_access_token") or "")[-8:]}, f)
    os.chmod(path + ".tmp", 0o600)
    os.replace(path + ".tmp", path)
    log.info("instagram token refreshed (expires in %s days)", int(j.get("expires_in") or 0) // 86400)
    return True


def check(data_dir: str, opts: Dict) -> Tuple[bool, str]:
    """(ok, message) describing whether posting can work, for the page."""
    if not opts.get("instagram_user_id") or not token(data_dir, opts):
        return False, "Instagram isn't connected yet"
    if not opts.get("github_repo") or not opts.get("github_token"):
        return False, "Image hosting (GitHub repo) isn't set up yet"
    return True, "Instagram connected"


# -- hosting -----------------------------------------------------------------

def host_image(repo: str, gh_token: str, pid: str, jpeg: bytes) -> str:
    path = "posts/%s.jpg" % pid
    j = _req("PUT", "https://api.github.com/repos/%s/contents/%s" % (repo, path),
             body=json.dumps({"message": "Add %s" % path, "content": base64.b64encode(jpeg).decode()}).encode(),
             headers={"Authorization": "Bearer " + gh_token, "Accept": "application/vnd.github+json",
                      "Content-Type": "application/json", "User-Agent": "cat-studio"})
    url = (j.get("content") or {}).get("download_url")
    if not url:
        raise PostError("GitHub accepted the image but returned no download URL")
    return url


# -- publish -----------------------------------------------------------------

def publish(data_dir: str, opts: Dict, pid: str, jpeg: bytes, caption: str) -> Tuple[str, Optional[str], str]:
    """Returns (media id, permalink or None, public image URL)."""
    ok, why = check(data_dir, opts)
    if not ok:
        raise PostError(why)
    uid = str(opts["instagram_user_id"]).strip()
    tok = token(data_dir, opts)
    graph = graph_for(tok)
    image_url = host_image(opts["github_repo"].strip(), opts["github_token"].strip(), pid, jpeg)
    log.info("image hosted for %s; creating container", pid)
    # raw.githubusercontent.com can take a moment to serve a brand-new file.
    time.sleep(5)
    c = _req("POST", "%s/%s/media" % (graph, uid),
             {"image_url": image_url, "caption": caption, "access_token": tok})
    cid = c.get("id")
    if not cid:
        raise PostError("Instagram did not return a container id")
    for _ in range(30):
        s = _req("GET", "%s/%s" % (graph, cid), {"fields": "status_code,status", "access_token": tok})
        code = s.get("status_code")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise PostError("Instagram could not process the image: %s" % (s.get("status") or code))
        time.sleep(4)
    else:
        raise PostError("Instagram took too long to process the image")
    m = _req("POST", "%s/%s/media_publish" % (graph, uid), {"creation_id": cid, "access_token": tok})
    mid = m.get("id")
    if not mid:
        raise PostError("Instagram did not return a media id")
    link = None
    try:
        link = _req("GET", "%s/%s" % (graph, mid), {"fields": "permalink", "access_token": tok}).get("permalink")
    except PostError as e:
        log.warning("posted %s but could not read its permalink: %s", mid, e)
    log.info("published %s as %s", pid, mid)
    return mid, link, image_url
