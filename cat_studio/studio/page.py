"""The sidebar page. Plain HTML forms; the only script uploads reference photos.

Same rules as the other add-ons' ingress pages: every URL relative (ingress
serves under a rotating prefix), everything interpolated escaped, inline CSS
with ``prefers-color-scheme`` for dark mode (theme variables do not cross the
iframe).
"""

from __future__ import annotations

import html
import os
from datetime import datetime
from typing import Dict, List, Optional

from . import ha


def _e(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


CSS = """
:root{--bg:#f6f5f2;--card:#fff;--ink:#1d1d1f;--sub:#6e6e73;--line:#e3e1dc;--accent:#d9822b;--accent-ink:#fff;
--ok:#2e7d4f;--err:#b3261e;--chip:#f1ede6;--gold:#b7791f;--gold-bg:#fdf3e1}
@media (prefers-color-scheme:dark){:root{--bg:#141414;--card:#1f1f1f;--ink:#f2f2f2;--sub:#a1a1a6;--line:#333;
--accent:#e8943f;--accent-ink:#1a1a1a;--chip:#2a2a2a;--gold:#f0b85a;--gold-bg:#3a2d17}}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:18px 16px 60px}
h1{font-size:24px;margin:0}h2{font-size:17px;margin:0}
.head{display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between}
.sub{color:var(--sub);font-size:13px;margin-top:2px}
section{margin-top:28px}.sec{display:flex;align-items:baseline;justify-content:space-between;gap:10px;margin-bottom:10px}
.count{color:var(--sub);font-size:13px;font-weight:400;margin-left:6px}
button,.btn{font:inherit;font-size:14px;border:1px solid var(--line);background:var(--card);color:var(--ink);
border-radius:10px;padding:8px 14px;cursor:pointer;white-space:nowrap;text-decoration:none;display:inline-flex;align-items:center;gap:6px}
button.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-ink);font-weight:600}
button.quiet{border-color:transparent;background:transparent;color:var(--sub)}
button:disabled{opacity:.5;cursor:default}
.banner{border-radius:12px;padding:10px 14px;margin-top:14px;background:var(--card);border:1px solid var(--line);display:flex;gap:10px;align-items:center}
.banner.err{border-color:var(--err);color:var(--err)}.banner.ok{border-color:var(--ok)}
.spin{width:14px;height:14px;border:2px solid var(--line);border-top-color:var(--accent);border-radius:50%;animation:s 1s linear infinite;flex:none}
@keyframes s{to{transform:rotate(360deg)}}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;overflow:hidden;display:flex;flex-direction:column}
.card a.img{display:block;position:relative;aspect-ratio:4/5;background:var(--chip)}
.card a.img img{width:100%;height:100%;object-fit:cover;display:block}
.badge{position:absolute;left:10px;top:10px;background:var(--gold-bg);color:var(--gold);font-size:12px;font-weight:600;border-radius:20px;padding:3px 9px}
.card form{padding:12px;display:flex;flex-direction:column;gap:8px;flex:1}
textarea,input[type=text]{font:inherit;font-size:14px;width:100%;border:1px solid var(--line);border-radius:10px;padding:8px 10px;background:var(--bg);color:var(--ink);resize:vertical}
label.f{font-size:12px;color:var(--sub);margin-bottom:-4px}
.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:auto;padding-top:4px}
.empty{color:var(--sub);background:var(--card);border:1px dashed var(--line);border-radius:14px;padding:22px;text-align:center}
.queue{display:flex;flex-direction:column;gap:10px}
.row{display:flex;gap:12px;align-items:center;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:8px}
.row img{width:64px;height:80px;object-fit:cover;border-radius:8px;flex:none;background:var(--chip)}
.row .txt{flex:1;min-width:0}.row .when{font-weight:600;font-size:14px}
.row .cap{color:var(--sub);font-size:13px;overflow:hidden;text-overflow:ellipsis;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
.row .err{color:var(--err);font-size:12px}
.row form{display:flex;gap:2px;flex:none}.row button{padding:6px 9px}
.strip{display:grid;grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:8px}
.strip a,.strip div.ref{position:relative;display:block;aspect-ratio:4/5;border-radius:10px;overflow:hidden;background:var(--chip)}
.strip img{width:100%;height:100%;object-fit:cover;display:block}
.strip div.ref{aspect-ratio:1}
.strip .x{position:absolute;right:4px;top:4px;margin:0}.strip .x button{padding:2px 8px;border-radius:20px;font-size:13px;background:rgba(0,0,0,.55);color:#fff;border:0}
.strip .t{position:absolute;left:0;right:0;bottom:0;font-size:11px;color:#fff;padding:12px 6px 4px;background:linear-gradient(transparent,rgba(0,0,0,.6))}
.upl{display:flex;gap:10px;align-items:center;margin-top:10px;color:var(--sub);font-size:13px}
.compare{display:flex;gap:10px;align-items:center}
.compare a{position:relative;width:72px;flex:none;aspect-ratio:4/5;border-radius:8px;overflow:hidden;background:var(--chip)}
.compare img{width:100%;height:100%;object-fit:cover;display:block}
.compare span{position:absolute;left:0;right:0;bottom:0;font-size:10px;color:#fff;text-align:center;padding:8px 2px 2px;background:linear-gradient(transparent,rgba(0,0,0,.65))}
.ctext{font-size:13px;color:var(--sub)}
.strip div.lib{position:relative;aspect-ratio:1;border-radius:10px;overflow:hidden;background:var(--chip)}
details summary{cursor:pointer;color:var(--sub);font-size:13px}
details p{font-size:13px;color:var(--sub);margin:6px 0 0}
"""

JS = """
<script>
(function(){
  function hook(inputId, msgId, path){
    var inp=document.getElementById(inputId);if(!inp)return;
    inp.addEventListener('change',async function(){
      var msg=document.getElementById(msgId);var n=0,added=0,skipped=0,total=inp.files.length;
      for(const f of inp.files){msg.textContent='Uploading '+(++n)+' of '+total+'…';
        var r=await fetch(path,{method:'PUT',body:f,headers:{'Content-Type':f.type||'application/octet-stream'}});
        if(r.status===200){added++;}else if(r.status===409||r.status===422){skipped++;}
        else{msg.textContent='Upload failed: '+(await r.text());return;}}
      msg.textContent='Added '+added+(skipped?', skipped '+skipped+' (duplicates or too small)':'')+'.';
      setTimeout(function(){location.reload();},900);
    });
  }
  hook('refs','upmsg','refs');hook('libup','libmsg','library');
})();
</script>
"""


def _img(pid: str, thumb: bool, v, variant: str = "") -> str:
    return "img/%s%s%s.jpg?v=%s" % (_e(pid), "_" + variant if variant else "", "_t" if thumb else "", _e(int(v or 0)))


def _tags(p: Dict) -> str:
    return " ".join("#" + t for t in p.get("hashtags") or [])


def candidate(p: Dict) -> str:
    v = p.get("regenerated") or p.get("created")
    badge = "<span class=badge>Golden hour</span>" if p.get("golden") else ""
    if p.get("source") == "photo":
        cur = p.get("variant") or "e"
        other = "o" if cur == "e" else "e"
        has_edit = not p.get("edit_error")
        compare = """<div class=compare><a href="%s" target=_blank><img src="%s" alt=""><span>%s</span></a>
<div class=ctext>%s</div></div>""" % (
            _img(p["id"], False, v, other), _img(p["id"], True, v, other),
            "Edited" if other == "e" else "Your original",
            ("Posting the <b>edit</b>." if cur == "e" else "Posting <b>your original</b>.") if has_edit
            else "Gemini couldn't edit this one, so it posts as you took it.")
        switch = ("<button name=op value=variant_%s>Use %s</button>" % (other, "edit" if other == "e" else "original")
                  if has_edit else "")
        details = "<details><summary>Grade</summary><p>%s</p></details>" % _e(p.get("lighting"))
        regen = "New edit"
    else:
        compare, switch = "", ""
        details = "<details><summary>Scene · AI generated</summary><p>%s</p></details>" % _e(p.get("scene"))
        regen = "New take"
    return """<div class=card id="c-%(id)s"><a class=img href="%(full)s" target=_blank>
<img src="%(thumb)s" alt="" loading=lazy>%(badge)s</a>
<form method=post action=act><input type=hidden name=id value="%(id)s">%(compare)s
<label class=f>Caption</label><textarea name=caption rows=2>%(cap)s</textarea>
<label class=f>Hashtags</label><input type=text name=tags value="%(tags)s">
%(details)s
<div class=actions><button class=primary name=op value=approve>Add to queue</button>%(switch)s
<button name=op value=regen>%(regen)s</button><button class=quiet name=op value=remove>Remove</button></div>
</form></div>""" % {"id": _e(p["id"]), "full": _img(p["id"], False, v), "thumb": _img(p["id"], True, v),
                    "badge": badge, "cap": _e(p.get("caption")), "tags": _e(_tags(p)), "details": details,
                    "compare": compare, "switch": switch, "regen": regen}


def queue_row(p: Dict, i: int, n: int, slot: Optional[datetime], now: datetime, posting: bool) -> str:
    when = ha.when(slot, now) if (slot and posting) else ("#%d in line" % (i + 1))
    err = "<div class=err>Last try failed: %s</div>" % _e(p["error"]) if p.get("error") else ""
    v = p.get("regenerated") or p.get("created")
    return """<div class=row><a href="%s" target=_blank><img src="%s" alt="" loading=lazy></a>
<div class=txt><div class=when>%s</div><div class=cap>%s</div>%s</div>
<form method=post action=act><input type=hidden name=id value="%s">
<button name=op value=up title="Move up" %s>↑</button><button name=op value=down title="Move down" %s>↓</button>
<button name=op value=unqueue title="Back to review">✕</button></form></div>""" % (
        _img(p["id"], False, v), _img(p["id"], True, v), _e(when), _e(p.get("caption")), err, _e(p["id"]),
        "disabled" if i == 0 else "", "disabled" if i == n - 1 else "")


def render(snap: Dict, refs: List[str], lib: Dict, opts: Dict, job: Optional[str], started: Optional[float],
           error: Optional[str], note: Optional[str], ig_ok: bool, ig_msg: str, now: datetime) -> str:
    name = (opts.get("cat_name") or "").strip() or "your cat"
    times = ha.parse_times(opts.get("post_times"))
    posting = bool(opts.get("posting_enabled")) and ig_ok
    slots = ha.upcoming_slots(times, now, max(len(snap["queue"]), 1))
    n_cand = int(opts.get("candidates_per_day") or 2)

    bits = []
    if posting:
        bits.append("Posting at " + ", ".join(ha.clock(now.replace(hour=h, minute=m)) for h, m in times))
    elif opts.get("posting_enabled"):
        bits.append("Posting is on, but " + ig_msg[0].lower() + ig_msg[1:])
    else:
        bits.append("Posting is off" + (" · " + ig_msg if not ig_ok else ""))
    gt = ha.parse_times([opts.get("generate_time") or "06:00"])
    source = opts.get("source") or "photos"
    if gt:
        bits.append("%d new %s daily at %s" % (
            n_cand, {"photos": "photos from your library", "ai": "AI scenes", "mix": "posts"}.get(source, "photos"),
            ha.clock(now.replace(hour=gt[0][0], minute=gt[0][1]))))

    banners = ""
    if job:
        banners += "<div class=banner><span class=spin></span><div>%s… %ds. Each photo takes about 20 seconds.</div></div>" % (
            _e(job), int(now.timestamp() - (started or now.timestamp())))
    elif error:
        banners += "<div class='banner err'><span aria-hidden=true>⚠︎</span><div>%s</div></div>" % _e(error)
    elif note:
        banners += "<div class='banner ok'>%s</div>" % _e(note)
    if not (opts.get("gemini_api_key") or "").strip():
        banners += "<div class='banner err'>No Gemini API key. Open Settings → Apps → Cat Studio → Configuration.</div>"

    busy = " disabled" if job else ""
    cands = snap["candidates"]
    cand_html = ("<div class=grid>%s</div>" % "".join(candidate(p) for p in reversed(cands)) if cands else
                 "<div class=empty>Nothing to review. New photos arrive every morning.</div>")

    q = snap["queue"]
    if q:
        q_html = "<div class=queue>%s</div>" % "".join(
            queue_row(p, i, len(q), slots[i] if i < len(slots) else None, now, posting) for i, p in enumerate(q))
    else:
        q_html = "<div class=empty>The queue is empty. Approved photos line up here.</div>"
    post_now = ("<form method=post action=act><input type=hidden name=op value=postnow>"
                "<button%s>Post next now</button></form>" % busy) if (posting and q) else ""

    posted = snap["posted"][:24]
    posted_html = ""
    if posted:
        tiles = []
        for p in posted:
            t = datetime.fromtimestamp(p["posted"])
            href = _e(p.get("permalink")) if p.get("permalink") else _img(p["id"], False, p.get("created"))
            tiles.append("<a href='%s' target=_blank rel=noopener><img src='%s' alt='' loading=lazy><span class=t>%s</span></a>" % (
                href, _img(p["id"], True, p.get("created")), _e(ha.when(t, now))))
        posted_html = "<section><div class=sec><h2>Posted<span class=count>%d</span></h2></div><div class=strip>%s</div></section>" % (
            len(snap["posted"]), "".join(tiles))

    lib_tiles = "".join("<div class=lib><img src='lib/%s_t.jpg' alt='' loading=lazy></div>" % _e(i)
                        for i in lib["recent"])
    low = " Running low: add more photos." if (source != "ai" and lib["unused"] < 2 * n_cand) else ""
    lib_html = """<section id=library><div class=sec><h2>Your photos<span class=count>%d unused of %d</span></h2></div>
<div class=strip>%s</div>
<div class=upl><label class=btn>Add photos<input id=libup type=file accept="image/*" multiple hidden></label>
<span id=libmsg>Add as many as you like. Blurry shots and near-duplicates are skipped automatically, and no photo is used twice.%s</span></div></section>""" % (
        lib["unused"], lib["total"], lib_tiles, _e(low))
    if source != "ai" and not lib["total"]:
        banners += "<div class='banner err'>No photos in your library yet. Add some under Your photos below.</div>"

    ref_tiles = "".join(
        "<div class=ref><img src='ref/%s' alt='' loading=lazy><form class=x method=post action=act>"
        "<input type=hidden name=op value=delref><input type=hidden name=ref value='%s'>"
        "<button title='Remove'>✕</button></form></div>" % (_e(r), _e(r)) for r in refs)
    refs_html = """<section><div class=sec><h2>Reference photos for AI scenes<span class=count>%d</span></h2></div>
<div class=strip>%s</div>
<div class=upl><label class=btn>Add photos<input id=refs type=file accept="image/*" multiple hidden></label>
<span id=upmsg>Clear, well-lit shots of %s's face and markings work best. Every new photo uses all of them.</span></div></section>""" % (
        len(refs), ref_tiles, _e(name))

    refresh = "<meta http-equiv=refresh content=4>" if job else ""
    body = """<header class=head><div><h1>Cat Studio</h1><div class=sub>%s</div></div>
<form method=post action=act><input type=hidden name=op value=generate><button class=primary%s>Make %d more</button></form></header>
%s
<section id=review><div class=sec><h2>To review<span class=count>%d</span></h2></div>%s</section>
<section id=queue><div class=sec><h2>Queue<span class=count>%d</span></h2>%s</div>%s</section>
%s%s%s""" % (_e(" · ".join(bits)), busy, n_cand, banners, len(cands), cand_html, len(q), post_now, q_html,
           posted_html, lib_html, refs_html if source != "photos" else "")
    return """<!doctype html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1"><meta name=referrer content=no-referrer>
%s<title>Cat Studio</title><style>%s</style></head><body><main>%s</main>%s</body></html>""" % (refresh, CSS, body, JS)
