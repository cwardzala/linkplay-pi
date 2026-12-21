#!/usr/bin/env python3
"""
LinkPlay Now Playing — Raspberry Pi + Inky wHAT
Polls a LinkPlay device and renders current track info on the e-ink display.
"""

import argparse
import io
import os
import sys
import time

import requests
from PIL import Image, ImageDraw, ImageFont

# --- Config ---
# Override via --host CLI arg or LINKPLAY_HOST env var
DEVICE_URL      = f"http://{os.environ.get('LINKPLAY_HOST') or '192.168.0.186'}"
POLL_INTERVAL   = 3   # seconds between polls
SETTLE_SECS     = int(os.environ.get("LINKPLAY_SETTLE") or 2)
REQUEST_TIMEOUT = 5
SHOW_ART        = bool(os.environ.get("LINKPLAY_ART"))
ART_SIZE        = 130  # thumbnail side length in pixels

# Optional Home Assistant override. Music Assistant streams its whole queue to
# the speaker as one continuous DLNA track ("flow mode"), so the speaker keeps
# reporting the first track's metadata. When these are set, track info for
# DLNA playback is read from the Music Assistant media_player entity instead.
HA_URL    = (os.environ.get("LINKPLAY_HA_URL") or "").rstrip("/")
HA_TOKEN  = os.environ.get("LINKPLAY_HA_TOKEN") or ""
HA_ENTITY = os.environ.get("LINKPLAY_HA_ENTITY") or ""
HA_OVERRIDE_MODES = {"2"}  # DLNA

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FONTS = os.path.join(_ROOT, "fonts")

PLAYBACK_MODES = {
    "0":  "Idle",
    "1":  "AirPlay",
    "2":  "DLNA",
    "10": "Network",
    "11": "USB",
    "20": "HTTP",
    "31": "Spotify",
    "40": "Line-In",
    "41": "Bluetooth",
    "43": "Optical",
    "47": "Line-In 2",
    "51": "USB DAC",
}

# Analog inputs — no track metadata available
ANALOG_MODES = {"40", "43", "47"}
# Subset of analog inputs that show the vinyl graphic; others show source name only
VINYL_MODES  = {"40", "47"}   # Line-In, Line-In 2

STATUS_LABELS = {
    "play":  "Playing",
    "pause": "Paused",
    "stop":  "Stopped",
    "load":  "Loading",
}

MARGIN = 20
HEADER_H = 42
FOOTER_H = 34

# Grayscale drawing values — render in "L" mode so PIL antialises TrueType
# edges, then dither to the display palette at the end.
BG = 255  # white
FG = 0    # black

# --- Helpers ---

def hex_to_str(hex_str):
    try:
        if not hex_str or hex_str in ("", "00"):
            return ""
        return bytes.fromhex(hex_str).decode("utf-8", errors="replace")
    except (ValueError, AttributeError):
        return str(hex_str)


def str_to_hex(text):
    """Inverse of hex_to_str: encode text the way the LinkPlay API does."""
    return text.encode("utf-8").hex().upper() if text else ""


def _truetype(path, size, weight=None):
    font = ImageFont.truetype(path, size)
    if weight is not None:
        try:
            font.set_variation_by_axes([weight])
        except (AttributeError, OSError):
            pass
    return font


def load_fonts():
    playfair = os.path.join(_FONTS, "PlayfairDisplay.ttf")
    inter = os.path.join(_FONTS, "Inter.ttf")
    dejavu_bold = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    dejavu = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

    # Preferred: downloaded Playfair Display (serif title) + Inter (body)
    # Fallback: system DejaVu, then PIL default
    if os.path.exists(playfair) and os.path.exists(inter):
        try:
            return {
                "title":  _truetype(playfair, 34, weight=700),
                "artist": _truetype(inter,    22, weight=500),
                "album":  _truetype(inter,    17, weight=400),
                "meta":   _truetype(inter,    15, weight=400),
            }
        except (OSError, TypeError):
            pass

    try:
        return {
            "title":  ImageFont.truetype(dejavu_bold, 34),
            "artist": ImageFont.truetype(dejavu,      22),
            "album":  ImageFont.truetype(dejavu,      17),
            "meta":   ImageFont.truetype(dejavu,      15),
        }
    except (OSError, TypeError):
        pass

    d = ImageFont.load_default()
    return {"title": d, "artist": d, "album": d, "meta": d}


def truncate(draw, text, font, max_px):
    if not text:
        return text
    if draw.textlength(text, font=font) <= max_px:
        return text
    while len(text) > 1 and draw.textlength(text[:-1] + "…", font=font) > max_px:
        text = text[:-1]
    return text[:-1] + "…"


def wrap_text(draw, text, font, max_width, max_lines=2):
    """Split text into lines that fit max_width, up to max_lines."""
    words = text.split()
    lines, current = [], []
    for word in words:
        candidate = " ".join(current + [word])
        if draw.textlength(candidate, font=font) <= max_width:
            current.append(word)
        else:
            if current:
                lines.append(" ".join(current))
            current = [word]
        if len(lines) == max_lines:
            return lines
    if current:
        lines.append(truncate(draw, " ".join(current), font, max_width))
    return lines


def to_inky_palette(img_gray, inky):
    """
    Convert a grayscale ("L") image to Inky's palette format.
    Applies Floyd-Steinberg dithering so antialiased TrueType edges are
    preserved as a dither pattern rather than hard-thresholded to black/white.
    """
    img_bw = img_gray.convert("1", dither=Image.FLOYDSTEINBERG)
    img_l  = img_bw.convert("L")  # 0 = black pixel, 255 = white pixel
    # Map grayscale values → Inky palette indices (0=WHITE, 1=BLACK)
    lut    = [inky.BLACK] * 128 + [inky.WHITE] * 128
    img_indexed = img_l.point(lut)
    return Image.frombytes("P", img_gray.size, img_indexed.tobytes())


def draw_vinyl(draw, cx, cy, radius):
    """Draw a vinyl record icon centered at (cx, cy)."""
    r = radius
    draw.ellipse([cx-r, cy-r, cx+r, cy+r], fill=FG)
    for ring_r in [int(r * 0.93), int(r * 0.82), int(r * 0.71)]:
        draw.ellipse([cx-ring_r, cy-ring_r, cx+ring_r, cy+ring_r], outline=BG, width=1)
    lr = int(r * 0.42)
    draw.ellipse([cx-lr, cy-lr, cx+lr, cy+lr], fill=BG)
    ir = int(r * 0.27)
    draw.ellipse([cx-ir, cy-ir, cx+ir, cy+ir], outline=FG, width=1)
    hr = max(4, int(r * 0.07))
    draw.ellipse([cx-hr, cy-hr, cx+hr, cy+hr], fill=FG)


# --- Cover art ---

_art_cache: dict = {}


def fetch_image(url, size, headers=None):
    art = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
    art.raise_for_status()
    return Image.open(io.BytesIO(art.content)).convert("L").resize(
        (size, size), Image.Resampling.LANCZOS
    )


def fetch_cover_art(artist, album, size):
    try:
        resp = requests.get(
            "https://itunes.apple.com/search",
            params={"term": f"{artist} {album}", "entity": "album", "limit": 1},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        results = resp.json().get("results", [])
        if not results:
            return None
        url = results[0].get("artworkUrl100", "")
        if not url:
            return None
        url = url.replace("100x100bb", "600x600bb")
        return fetch_image(url, size)
    except Exception as exc:
        print(f"[warn] Cover art: {exc}", file=sys.stderr)
        return None


def get_cover_art(cache_key, artist, album, size):
    if cache_key not in _art_cache:
        _art_cache[cache_key] = fetch_cover_art(artist, album, size)
    return _art_cache[cache_key]


def get_url_art(url, size):
    """Cover art from a direct image URL (e.g. Music Assistant's image proxy)."""
    if url not in _art_cache:
        headers = _ha_headers() if HA_URL and url.startswith(HA_URL) else None
        try:
            _art_cache[url] = fetch_image(url, size, headers=headers)
        except Exception as exc:
            print(f"[warn] Cover art: {exc}", file=sys.stderr)
            _art_cache[url] = None
    return _art_cache[url]


def draw_fallback_art(draw, x, y, size):
    """Placeholder icon drawn when cover art is enabled but unavailable."""
    pad = size // 6
    draw.rectangle([x, y, x + size - 1, y + size - 1], outline=FG, width=1)
    s   = size - pad * 2
    # Notehead (filled oval, lower-left)
    nw  = max(6, s // 3)
    nh  = max(4, s // 4)
    nx  = x + pad + s // 8
    ny  = y + pad + s - nh
    draw.ellipse([nx, ny, nx + nw, ny + nh], fill=FG)
    # Stem (rectangle, right edge of notehead up to top quarter)
    sw  = max(1, size // 30)
    stx = nx + nw - sw
    sty = y + pad + s // 5
    draw.rectangle([stx, sty, stx + sw, ny + nh // 2], fill=FG)
    # Flag (short diagonal line at stem top)
    draw.line([stx + sw, sty, stx + sw + s // 4, sty + s // 5], fill=FG, width=sw)


# --- API ---

def get_player_status():
    try:
        resp = requests.get(
            f"{DEVICE_URL}/httpapi.asp?command=getPlayerStatus",
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:
        print(f"[warn] API error: {exc}", file=sys.stderr)
        return None


# Returned by get_ha_media() when Home Assistant could not be reached, so the
# caller can keep the last good metadata instead of flashing stale speaker data.
HA_UNAVAILABLE = object()


def ha_configured():
    return bool(HA_URL and HA_TOKEN and HA_ENTITY)


def _ha_headers():
    return {"Authorization": f"Bearer {HA_TOKEN}"}


def get_ha_media():
    """Current track from the Home Assistant entity, None if it isn't playing."""
    try:
        resp = requests.get(
            f"{HA_URL}/api/states/{HA_ENTITY}",
            headers=_ha_headers(),
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        print(f"[warn] Home Assistant error: {exc}", file=sys.stderr)
        return HA_UNAVAILABLE

    if data.get("state") not in ("playing", "paused"):
        return None
    attrs = data.get("attributes") or {}
    title = attrs.get("media_title") or ""
    if not title:
        return None
    picture = attrs.get("entity_picture") or ""
    if picture.startswith("/"):
        picture = HA_URL + picture
    return {
        "title":   title,
        "artist":  attrs.get("media_artist") or "",
        "album":   attrs.get("media_album_name") or "",
        "picture": picture,
    }


def apply_ha_override(status, media):
    """Return status with track fields replaced by Home Assistant metadata."""
    if not status or not media or str(status.get("mode", "")) not in HA_OVERRIDE_MODES:
        return status
    merged = dict(status)
    merged["Title"]   = str_to_hex(media["title"])
    merged["Artist"]  = str_to_hex(media["artist"])
    merged["Album"]   = str_to_hex(media["album"])
    merged["art_url"] = media["picture"]
    return merged


def needs_update(prev, curr):
    if (prev is None) != (curr is None):
        return True
    if prev is None:
        return False
    return any(
        prev.get(k) != curr.get(k)
        for k in ("status", "Title", "Artist", "Album", "mode", "vol")
    )


# --- Rendering ---

def render(inky, fonts, status):
    W, H = inky.width, inky.height

    # Render to grayscale so PIL antialiases TrueType edges naturally.
    # to_inky_palette() dithers this down to the display's 2-color palette.
    img  = Image.new("L", (W, H), BG)
    draw = ImageDraw.Draw(img)

    # Header bar
    draw.rectangle([0, 0, W, HEADER_H], fill=FG)
    header = "NOW PLAYING"
    hw = draw.textlength(header, font=fonts["meta"])
    draw.text(
        ((W - hw) / 2, (HEADER_H - fonts["meta"].size) / 2), header, font=fonts["meta"], fill=BG
    )

    # Idle / no device
    is_idle = (
        status is None
        or (status.get("status") in ("stop", "") and not hex_to_str(status.get("Title", "")))
    )
    if is_idle:
        msg = "Nothing Playing" if status else "No Device"
        mw = draw.textlength(msg, font=fonts["artist"])
        draw.text(
            ((W - mw) / 2, (H - fonts["artist"].size) / 2), msg, font=fonts["artist"], fill=FG
        )
        inky.set_image(to_inky_palette(img, inky))
        try:
            inky.show(busy_wait=False)
        except TypeError:
            inky.show()
        return

    pb_status = status.get("status", "")
    title  = hex_to_str(status.get("Title", "")) or "Unknown Track"
    artist = hex_to_str(status.get("Artist", ""))
    album  = hex_to_str(status.get("Album", ""))
    raw_mode = str(status.get("mode", ""))
    mode     = PLAYBACK_MODES.get(raw_mode, "")
    vol      = status.get("vol", "")

    content_top    = HEADER_H + 8
    content_bottom = H - FOOTER_H

    if raw_mode in VINYL_MODES:
        # Line-In — centered vinyl graphic, no track metadata
        vinyl_r  = 44
        vinyl_cx = W // 2
        vinyl_cy = (content_top + content_bottom) // 2
        draw_vinyl(draw, vinyl_cx, vinyl_cy, vinyl_r)
    elif raw_mode in ANALOG_MODES:
        # Other analog input (e.g. Optical) — centered source name, no metadata
        label = mode or "Input"
        lw = draw.textlength(label, font=fonts["title"])
        ly = (content_top + content_bottom - fonts["title"].size) // 2
        draw.text(((W - lw) / 2, ly), label, font=fonts["title"], fill=FG)
    else:
        # Cover art — cache key is the raw Album hex (already unique per album name),
        # falling back to Title hex when no album is present.
        if SHOW_ART and status.get("art_url"):
            art_img = get_url_art(status["art_url"], ART_SIZE)
        elif SHOW_ART:
            album_hex = (status.get("Album") or "").strip()
            title_hex = (status.get("Title") or "").strip()
            cache_key = album_hex if (album_hex and album_hex != "00") else title_hex
            art_img   = get_cover_art(cache_key, artist, album, ART_SIZE) if cache_key else None
        else:
            art_img = None

        art_y = (content_top + content_bottom - ART_SIZE) // 2
        if SHOW_ART:
            if art_img:
                img.paste(art_img, (MARGIN, art_y))
            else:
                draw_fallback_art(draw, MARGIN, art_y, ART_SIZE)

        # Text column: right of art when shown, full width otherwise.
        text_left  = (MARGIN + ART_SIZE + 10) if SHOW_ART else MARGIN
        text_right = W - MARGIN
        text_w     = text_right - text_left
        text_cx    = (text_left + text_right) // 2

        title_lines  = wrap_text(draw, title, fonts["title"], text_w, max_lines=2)
        line_h       = fonts["title"].size + 5
        title_block  = len(title_lines) * line_h
        artist_block = (fonts["artist"].size + 8) if artist else 0
        album_block  = fonts["album"].size if album else 0
        block_h      = title_block + 10 + artist_block + album_block

        available = content_bottom - content_top
        y = content_top + max(0, (available - block_h) // 2)

        for line in title_lines:
            lw = draw.textlength(line, font=fonts["title"])
            draw.text((text_cx - lw / 2, y), line, font=fonts["title"], fill=FG)
            y += line_h
        y += 10

        if artist:
            a  = truncate(draw, artist, fonts["artist"], text_w)
            aw = draw.textlength(a, font=fonts["artist"])
            draw.text((text_cx - aw / 2, y), a, font=fonts["artist"], fill=FG)
            y += fonts["artist"].size + 8

        if album:
            al  = truncate(draw, album, fonts["album"], text_w)
            alw = draw.textlength(al, font=fonts["album"])
            draw.text((text_cx - alw / 2, y), al, font=fonts["album"], fill=FG)

    # Footer separator
    draw.line([MARGIN, H - FOOTER_H, W - MARGIN, H - FOOTER_H], fill=FG, width=1)

    footer_y = H - FOOTER_H + 7
    if mode:
        draw.text((MARGIN, footer_y), mode, font=fonts["meta"], fill=FG)

    status_label = STATUS_LABELS.get(pb_status, "")
    right_parts  = [p for p in [status_label, f"Vol {vol}" if vol else ""] if p]
    right_text   = "  •  ".join(right_parts)
    if right_text:
        rw = draw.textlength(right_text, font=fonts["meta"])
        draw.text((W - MARGIN - rw, footer_y), right_text, font=fonts["meta"], fill=FG)

    inky.set_image(to_inky_palette(img, inky))
    try:
        inky.show(busy_wait=False)
    except TypeError:
        inky.show()


# --- Debouncer ---

class Debouncer:
    """Coalesces rapid state changes; renders only after state has settled.

    The settle timer starts on the *first* change in a burst and does not
    reset when subsequent changes arrive. This prevents incremental metadata
    updates (status → title → artist → album arriving one poll apart) from
    continuously deferring the render.
    """

    def __init__(self, settle_secs):
        self.settle_secs = settle_secs
        self._queued     = None
        self._first_seen = None  # time of the first change in this burst

    @property
    def pending(self):
        return self._queued is not None

    @property
    def latest(self):
        return self._queued

    def see(self, value, now):
        """Record the latest value. Only starts the timer on the first call."""
        if self._first_seen is None:
            self._first_seen = now
        self._queued = value

    def flush(self, now):
        """Return and clear the queued value if settled, else None."""
        if not self.pending or (now - self._first_seen) < self.settle_secs:
            return None
        value            = self._queued
        self._queued     = None
        self._first_seen = None
        return value

    def take(self):
        """Return and clear the queued value immediately, bypassing settle."""
        value            = self._queued
        self._queued     = None
        self._first_seen = None
        return value


# --- Main loop ---

def main():
    parser = argparse.ArgumentParser(description="LinkPlay Now Playing for Inky wHAT")
    parser.add_argument(
        "--host", metavar="IP", help="LinkPlay device IP (overrides LINKPLAY_HOST env var)"
    )
    args = parser.parse_args()

    global DEVICE_URL
    if args.host:
        DEVICE_URL = f"http://{args.host}"

    try:
        from display import get_display
        inky = get_display()
    except Exception as exc:
        sys.exit(f"Failed to initialize display: {exc}")

    inky.set_border(inky.WHITE)
    fonts = load_fonts()

    print(f"Polling {DEVICE_URL} every {POLL_INTERVAL}s (settle delay: {SETTLE_SECS}s)")
    if ha_configured():
        print(f"DLNA track info from Home Assistant: {HA_ENTITY}")
    ha_media    = None
    debouncer   = Debouncer(SETTLE_SECS)
    prev_status = None
    first_run   = True

    while True:
        now    = time.monotonic()
        status = get_player_status()

        if ha_configured() and status and str(status.get("mode", "")) in HA_OVERRIDE_MODES:
            media = get_ha_media()
            if media is not HA_UNAVAILABLE:
                ha_media = media
            status = apply_ha_override(status, ha_media)

        compare = debouncer.latest if debouncer.pending else prev_status
        if first_run or needs_update(compare, status):
            debouncer.see(status, now)

        # On first run render immediately; afterwards wait for settle.
        s = debouncer.take() if first_run else debouncer.flush(now)

        if s is not None:
            title  = hex_to_str(s.get("Title", ""))  if s else ""
            artist = hex_to_str(s.get("Artist", "")) if s else ""
            album  = hex_to_str(s.get("Album", ""))  if s else ""
            print(f"[render] {s.get('status', '?') if s else 'no device'}"
                  f"  {title!r}  {artist!r}  {album!r}")
            render(inky, fonts, s)
            prev_status = s
            first_run   = False

        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
