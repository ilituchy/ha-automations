"""Scene ideas, captions and images from the Gemini API.

Two calls per post: a text model writes the scene and caption (``ideas``), an
image model renders the scene using the reference photos (``render``).

The style rules below are the result of reviewing test batches with the
owner: hyperreal and candid wins, perfectly centered symmetric portraits read
as AI, and slogans printed on objects look cheesy.
"""

from __future__ import annotations

import base64
import json
import logging
import random
import urllib.error
import urllib.request
from datetime import datetime
from typing import Dict, List, Tuple

log = logging.getLogger("studio.gemini")

API = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"

STYLE = (
    "Style: hyperrealistic, indistinguishable from a real candid iPhone photo. Real depth of "
    "field, believable fur detail and shadows, true-to-life colors. Composition must feel candid "
    "and imperfect: the cat is OFF-CENTER (rule of thirds or awkwardly near an edge), body turned "
    "or angled rather than square to the camera, head slightly tilted or glancing sideways, the "
    "scene asymmetric and a little cluttered, the camera slightly tilted or shot from a low/high "
    "handheld angle, maybe a bit of motion blur or something partly cropped at the frame edge. "
    "Never a perfectly centered, symmetrical, posed portrait. The humor comes from the situation "
    "and the cat's deadpan attitude, not from cartoonish exaggeration: no anthropomorphic body, "
    "no human hands for paws, no glossy CGI look, no oversaturation, no extra limbs. "
    "No text, captions, watermarks, logos, brand names or slogans anywhere, including on mugs, "
    "boxes, signs and clothing."
)

GOLDEN = ("warm golden-hour sunlight: a low sun, glowing amber rim light through his white fur, "
          "long soft shadows, a gentle haze")
OTHER_LIGHT = [
    "soft natural window light",
    "cozy warm lamp light in the evening",
    "bright clear midday daylight",
    "blue-hour dusk outside with warm interior lights",
    "soft overcast daylight",
    "sunset light with pink and orange sky",
]

LIKED = [
    "sitting in the driver's seat at a fast-food drive-thru window, one paw on the door, staring at the worker",
    "sitting inside an open Christmas tree box surrounded by the unassembled tree and tangled lights",
    "curled on top of a half-packed suitcase on a messy bed, glancing sideways like he's coming on the trip",
    "wedged into a bathroom sink that is too small for him, squinting, toothbrush knocked over",
    "sitting on a surfboard on the ocean at sunset",
]


class GeminiError(RuntimeError):
    pass


def _call(model: str, key: str, body: Dict, timeout: float = 180.0) -> Dict:
    req = urllib.request.Request(API % model, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            pass
        raise GeminiError("Gemini %s returned HTTP %d: %s" % (model, e.code, str(detail)[:300]))
    except urllib.error.URLError as e:
        raise GeminiError("Could not reach Gemini: %s" % e.reason)


def pick_lighting(made: int, every: int) -> Tuple[str, bool]:
    """Every ``every``-th image is golden hour; the rest rotate at random."""
    if every <= 1 or made % every == every - 1:
        return GOLDEN, True
    return random.choice(OTHER_LIGHT), False


def ideas(key: str, model: str, cat: str, n: int, lights: List[str], recent: List[str],
          today: datetime) -> List[Dict]:
    """``n`` scene ideas with captions, one per entry of ``lights``."""
    slots = "\n".join("%d. lighting: %s" % (i + 1, l) for i, l in enumerate(lights))
    prompt = f"""You plan posts for a cat Instagram account. The cat is {cat or 'the cat'}: a big, very fluffy white cat
with a black cap patch and black tail, with a calm, unimpressed, slightly regal personality.

Today is {today.strftime('%A, %B')} {today.day}, {today.year}. Lean into the season and any holiday coming up in the
next two weeks for some ideas, but not all of them.

Write {n} post ideas. Each is a funny but completely plausible real-life situation, photographed candidly on a
phone. The joke is the situation plus his deadpan face, never costumes on a cartoon cat or impossible physics.
Mix everyday-home moments with out-in-the-world ones. Examples of ideas the owner loved:
{chr(10).join('- ' + s for s in LIKED)}

Do NOT repeat or closely resemble any of these recent ideas:
{chr(10).join('- ' + s for s in recent[-60:]) or '- (none yet)'}

Each idea must suit its assigned lighting (golden hour means outdoors or by a sunny window late in the day):
{slots}

For each idea return:
- "scene": one detailed paragraph describing the photo for an image model: setting, what he is doing, props,
  camera position. Write it like a quick candid snapshot: he is off to one side of the frame, angled or
  mid-glance, never centered facing the camera like a portrait. No text or brands in the scene.
- "caption": the Instagram caption in his voice: dry, deadpan, one or two short lines, at most one emoji.
- "hashtags": 8 to 12 relevant hashtags without the # sign, mixing broad (cats, catsofinstagram) and niche.

Return a JSON array of {n} objects in the same order as the lighting list."""
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 1.1},
    }
    resp = _call(model, key, body, timeout=90)
    try:
        text = "".join(p.get("text", "") for p in resp["candidates"][0]["content"]["parts"])
        out = json.loads(text)
    except (KeyError, IndexError, ValueError) as e:
        raise GeminiError("Gemini returned ideas I could not read (%s)" % type(e).__name__)
    if isinstance(out, dict):
        out = next((v for v in out.values() if isinstance(v, list)), [out])
    good = []
    for o in out[:n]:
        if not isinstance(o, dict) or not o.get("scene"):
            continue
        tags = [str(t).lstrip("#").replace(" ", "") for t in (o.get("hashtags") or []) if str(t).strip()]
        good.append({"scene": str(o["scene"]).strip(), "caption": str(o.get("caption") or "").strip(),
                     "hashtags": tags[:15]})
    if not good:
        raise GeminiError("Gemini returned no usable ideas")
    return good


def render(key: str, model: str, cat_name: str, cat_desc: str, scene: str, lighting: str,
           refs: List[bytes]) -> bytes:
    """One image of the scene, with the reference photos attached. Returns PNG/JPEG bytes."""
    if not refs:
        raise GeminiError("Add at least one reference photo of your cat on the page first")
    name = cat_name or "the cat"
    parts = [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(b).decode()}}
             for b in refs[:10]]
    parts.append({"text": (
        f"The cat in the reference photos is {name}. {cat_desc} Keep his markings, face shape and fur "
        f"exactly like the reference so he is clearly recognizable. He is a big, very fluffy, round-chested "
        f"cat with a calm, unimpressed, slightly regal expression.\n\n{STYLE}\n\nLighting: {lighting}.\n\n"
        f"Create this photo of {name}: {scene}")})
    body = {
        "contents": [{"parts": parts}],
        "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "4:5"}},
    }
    resp = _call(model, key, body)
    for cand in resp.get("candidates", []):
        for p in (cand.get("content") or {}).get("parts", []):
            d = p.get("inline_data") or p.get("inlineData")
            if d and d.get("data"):
                return base64.b64decode(d["data"])
    reason = (resp.get("candidates") or [{}])[0].get("finishReason") or resp.get("promptFeedback")
    raise GeminiError("Gemini returned no image (%s)" % (reason or "no reason given"))


# ---------------------------------------------------------------------------
# Your own photos: a lighting and color grade, nothing else.
# ---------------------------------------------------------------------------

#: The owner's rule for real photos: the edit adjusts light and tone to make
#: the photo look cooler, and changes nothing in it.
GOLDEN_GRADE = ("a warm golden-hour grade: soft amber warmth, a gentle glow on the highlights of the white fur, "
                "slightly lifted shadows, like late-afternoon sun")
OTHER_GRADES = [
    "a clean, bright, airy grade: balanced exposure, true whites in the fur, crisp but natural contrast",
    "a warm, cozy film-like grade: soft contrast, creamy highlights, slightly warm shadows",
    "a moody, cinematic grade: deeper shadows, rich but natural colors, soft light on the cat's face",
    "a crisp daylight grade: corrected white balance, vivid but realistic color, clear detail in the fur",
]


def pick_grade(made: int, every: int) -> Tuple[str, bool]:
    if every <= 1 or made % every == every - 1:
        return GOLDEN_GRADE, True
    return random.choice(OTHER_GRADES), False


def edit_photo(key: str, model: str, photo: bytes, grade: str) -> bytes:
    """Re-grade a real photo's lighting and tone. Returns image bytes."""
    prompt = (
        "This is a real photo of my cat. Edit ONLY its lighting, exposure, white balance and color grade, applying "
        f"{grade}. Everything else must stay exactly as it is: the same cat with the same face, eyes, expression, "
        "fur, markings, body and pose; the same background, objects and people; the same framing and crop. "
        "Do not add, remove, move, reshape, retouch, smooth, beautify or restyle anything, and do not change any "
        "detail of the cat. No text, borders or vignettes. Return the same photograph with better light and color."
    )
    body = {
        "contents": [{"parts": [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(photo).decode()}},
                                {"text": prompt}]}],
        "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "4:5"}},
    }
    resp = _call(model, key, body)
    for cand in resp.get("candidates", []):
        for p in (cand.get("content") or {}).get("parts", []):
            d = p.get("inline_data") or p.get("inlineData")
            if d and d.get("data"):
                return base64.b64decode(d["data"])
    reason = (resp.get("candidates") or [{}])[0].get("finishReason") or resp.get("promptFeedback")
    raise GeminiError("Gemini returned no edited image (%s)" % (reason or "no reason given"))


def caption_photo(key: str, model: str, cat: str, photo: bytes, recent: List[str], today: datetime) -> Dict:
    """Caption and hashtags written from what is actually in the photo."""
    prompt = f"""This is a real photo of {cat or 'the cat'}, a big, very fluffy white cat with a black cap patch,
posted on his Instagram account. His personality is calm, unimpressed and slightly regal.

Write the caption in his voice: dry and deadpan, about exactly what is happening in this photo, one or two short
lines, at most one emoji. Today is {today.strftime('%B')} {today.day}; only mention a season or holiday if the photo
fits it. Do not reuse the wording of these recent captions:
{chr(10).join('- ' + c for c in recent[-30:]) or '- (none yet)'}

Also give 8 to 12 relevant hashtags without the # sign, mixing broad (cats, catsofinstagram) and niche.

Return JSON: {{"caption": "...", "hashtags": ["..."]}}"""
    body = {
        "contents": [{"parts": [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(photo).decode()}},
                                {"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 1.0},
    }
    resp = _call(model, key, body, timeout=90)
    try:
        text = "".join(p.get("text", "") for p in resp["candidates"][0]["content"]["parts"])
        o = json.loads(text)
        if isinstance(o, list):
            o = o[0]
    except (KeyError, IndexError, ValueError) as e:
        raise GeminiError("Gemini returned a caption I could not read (%s)" % type(e).__name__)
    tags = [str(t).lstrip("#").replace(" ", "") for t in (o.get("hashtags") or []) if str(t).strip()]
    return {"caption": str(o.get("caption") or "").strip(), "hashtags": tags[:15]}
