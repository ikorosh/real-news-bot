"""AI news images: Cloudflare Workers AI (FLUX) plus the AUREX watermark.

Every failure returns None, so the post falls back to the source image or to text.
"""
import base64
import io
import os

import requests

from .utils import log, now_utc

STYLE = (
    "Highly detailed surreal editorial poster artwork, like a modern art-director photo collage: grainy "
    "desaturated black and white photography with ONE bold saturated accent color (warm yellow, orange, or "
    "fiery orange-red, chosen to fit the story), used only on the key element such as a huge sun disc, a glow, "
    "light streaks or a field. One monumental symbolic main object at an impossible scale in the center, "
    "dramatic grainy clouds, floating rock or paper fragments, torn paper layers, halftone print texture, heavy "
    "film grain, motion blur light streaks, textured charcoal-gray or warm cream paper background, a tiny "
    "human figure seen from behind for scale when it fits. Dreamlike, cinematic, strong graphic composition "
    "with clean empty space, sharp focus on the main subject, one clear focal point, layered depth, 16:9. ")
NEGATIVE = (
    " No text, no letters, no words, no numbers, no typography, no labels, no logos, no watermark. "
    "No realistic human faces: use classical statues, silhouettes, hands, or figures seen from behind instead. "
    "No gore, no pastel colors, no more than one accent color, not split into panels.")
FONT_PATHS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "/usr/share/fonts/dejavu/DejaVuSans.ttf")


def _quota(state, cfg):
    usage = state.setdefault("ai_images", {"date": "", "count": 0})
    today = now_utc().strftime("%Y-%m-%d")
    if usage.get("date") != today:
        usage["date"], usage["count"] = today, 0
    return usage


def build_prompt(item):
    scene = (item.image_prompt or "").strip()
    if not scene:
        scene = "A symbolic scene that explains this technology news: %s" % item.title
    return STYLE + "Scene: " + scene + NEGATIVE


def watermark(data, text):
    """Small, letter-spaced, low-opacity mark at a fixed spot (bottom left).
    Silver on dark areas, charcoal on light areas."""
    from PIL import Image, ImageDraw, ImageFont, ImageStat

    image = Image.open(io.BytesIO(data)).convert("RGB")
    width, height = image.size
    size = max(14, round(width * 0.014))
    font = None
    for path in FONT_PATHS:
        if os.path.exists(path):
            font = ImageFont.truetype(path, size)
            break
    if font is None:
        try:
            font = ImageFont.load_default(size=size)
        except TypeError:
            font = ImageFont.load_default()
    spacing = round(size * 0.4)
    widths = [draw_w for draw_w in (font.getlength(ch) for ch in text)]
    total = sum(widths) + spacing * (len(text) - 1)
    x0, y0 = round(width * 0.026), height - round(height * 0.04) - size
    box = (x0, y0, min(width, x0 + int(total) + 1), min(height, y0 + size + 2))
    light = ImageStat.Stat(image.crop(box).convert("L")).mean[0] > 140
    color = (25, 25, 25, 140) if light else (200, 204, 210, 105)
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    x = x0
    for ch, w in zip(text, widths):
        draw.text((x, y0), ch, font=font, fill=color)
        x += w + spacing
    result = Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")
    out = io.BytesIO()
    result.save(out, format="JPEG", quality=92)
    return out.getvalue()


def generate(item, cfg, state):
    """Return JPEG bytes for this item, or None."""
    settings = cfg["ai_images"]
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    account = str(settings.get("account_id", "")).strip()
    if not settings.get("enabled") or not token or not account:
        if settings.get("enabled"):
            log("AI image skipped: CLOUDFLARE_API_TOKEN or ai_images.account_id is missing")
        return None
    usage = _quota(state, cfg)
    if usage["count"] >= settings["max_per_day"]:
        log("AI image skipped: daily limit (%d) reached" % settings["max_per_day"])
        return None
    url = "https://api.cloudflare.com/client/v4/accounts/%s/ai/run/%s" % (account, settings["model"])
    fields = {"prompt": (None, build_prompt(item)), "width": (None, str(settings["width"])),
              "height": (None, str(settings["height"]))}
    usage["count"] += 1
    try:
        response = requests.post(url, headers={"Authorization": "Bearer " + token},
                                 files=fields, timeout=(10, 60))
        body = response.json()
    except (requests.RequestException, ValueError) as error:
        log("AI image failed: %s" % type(error).__name__)
        return None
    image = (body.get("result") or {}).get("image") if isinstance(body, dict) else None
    if response.status_code != 200 or not body.get("success") or not image:
        errors = body.get("errors") if isinstance(body, dict) else None
        log("AI image failed: HTTP %s %s" % (response.status_code, str(errors)[:200]))
        if response.status_code == 429 or "allocation" in str(errors).lower():
            usage["count"] = settings["max_per_day"]   # free quota used up for today
        return None
    try:
        data = base64.b64decode(image)
        return watermark(data, str(settings.get("watermark", "AUREX")))
    except Exception as error:   # a broken image must never stop the post
        log("AI image could not be processed: %s" % type(error).__name__)
        return None
