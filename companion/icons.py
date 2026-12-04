"""
Button icons for the ESP32 Stream Deck.

Icon sources (the "icon" field of a button in config.json):
  "auto"              default - picked from the action (media key glyph, the launched .exe's icon,
                      the default browser for http links, the protocol handler for spotify: etc.)
  "builtin:<name>"    a glyph drawn here (see BUILTINS)
  "exe:<path>"        icon extracted from an .exe/.dll (env vars and * globs allowed)
  "icons/foo.png"     any image file, relative to the companion folder
  "none"              no icon

Every icon becomes a 48x48 RGBA image, then the device format: per pixel
RGB565 (little-endian) + 8-bit alpha = 6912 bytes, PackBits-style RLE for the
transfer, identified by its CRC32 so the ESP32 can cache it in flash.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import glob
import logging
import os
import shlex
import shutil
import winreg
import zlib
from pathlib import Path

from PIL import Image, ImageDraw

log = logging.getLogger("streamdeck")

BASE_DIR = Path(__file__).resolve().parent
GENERATED_DIR = BASE_DIR / "icons" / "generated"

SIZE = 48
SS = 4                    # supersampling factor for the drawn glyphs
GLYPH = (242, 245, 250, 255)
CLEAR = (0, 0, 0, 0)


# =============================================================================
# Built-in glyphs (designed on a 48x48 grid, drawn at 4x, downsampled)
# =============================================================================
def _p(*pts):
    return [(x * SS, y * SS) for x, y in pts]


def _b(x0, y0, x1, y1):
    return (x0 * SS, y0 * SS, x1 * SS, y1 * SS)


def _w(v):
    return int(round(v * SS))


class Glyph:
    def __init__(self):
        self.img = Image.new("RGBA", (SIZE * SS, SIZE * SS), CLEAR)
        self.d = ImageDraw.Draw(self.img)

    def line(self, pts, width, fill=GLYPH, round_caps=True):
        pts = _p(*pts)
        self.d.line(pts, fill=fill, width=_w(width), joint="curve")
        if round_caps:
            r = _w(width) / 2
            for x, y in (pts[0], pts[-1]):
                self.d.ellipse((x - r, y - r, x + r, y + r), fill=fill)

    def poly(self, pts, fill=GLYPH):
        self.d.polygon(_p(*pts), fill=fill)

    def rrect(self, box, radius, fill=None, outline=None, width=0):
        self.d.rounded_rectangle(_b(*box), radius=_w(radius), fill=fill,
                                 outline=outline, width=_w(width) if width else 0)

    def ellipse(self, box, fill=None, outline=None, width=0):
        self.d.ellipse(_b(*box), fill=fill, outline=outline, width=_w(width) if width else 0)

    def arc(self, box, start, end, width, fill=GLYPH):
        self.d.arc(_b(*box), start, end, fill=fill, width=_w(width))

    def slash(self):
        # cut a gap, then draw the strike-through
        self.line([(9, 7), (39, 41)], 8, fill=CLEAR)
        self.line([(9, 7), (39, 41)], 3.5)

    def done(self) -> Image.Image:
        return self.img.resize((SIZE, SIZE), Image.LANCZOS)


def _mic(g: Glyph):
    g.rrect((17, 5, 31, 29), 7, fill=GLYPH)
    g.arc((11, 13, 37, 35), 0, 180, 3.5)
    g.line([(24, 35), (24, 41)], 3.5)
    g.line([(17, 42), (31, 42)], 3.5)


def _headphones(g: Glyph):
    g.arc((8, 7, 40, 39), 180, 360, 3.5)
    g.line([(9.75, 23), (9.75, 27)], 3.5, round_caps=False)
    g.line([(38.25, 23), (38.25, 27)], 3.5, round_caps=False)
    g.rrect((6, 24, 16, 40), 3.5, fill=GLYPH)
    g.rrect((32, 24, 42, 40), 3.5, fill=GLYPH)


def _speaker(g: Glyph, x_off=0):
    g.poly([(5 + x_off, 18), (13 + x_off, 18), (24 + x_off, 8), (24 + x_off, 40),
            (13 + x_off, 30), (5 + x_off, 30)])


def b_mic():
    g = Glyph(); _mic(g); return g.done()


def b_mic_off():
    g = Glyph(); _mic(g); g.slash(); return g.done()


def b_headphones():
    g = Glyph(); _headphones(g); return g.done()


def b_headphones_off():
    g = Glyph(); _headphones(g); g.slash(); return g.done()


def b_play_pause():
    g = Glyph()
    g.poly([(5, 11), (5, 37), (24, 24)])
    g.rrect((28, 11, 33, 37), 1.5, fill=GLYPH)
    g.rrect((37, 11, 42, 37), 1.5, fill=GLYPH)
    return g.done()


def b_play():
    g = Glyph(); g.poly([(14, 8), (14, 40), (38, 24)]); return g.done()


def b_next():
    g = Glyph()
    g.poly([(5, 11), (5, 37), (21, 24)])
    g.poly([(21, 11), (21, 37), (37, 24)])
    g.rrect((37, 11, 42, 37), 1.5, fill=GLYPH)
    return g.done()


def b_prev():
    return b_next().transpose(Image.FLIP_LEFT_RIGHT)


def b_vol_up():
    g = Glyph(); _speaker(g, -1)
    g.line([(30, 24), (43, 24)], 3.5)
    g.line([(36.5, 17.5), (36.5, 30.5)], 3.5)
    return g.done()


def b_vol_down():
    g = Glyph(); _speaker(g, -1)
    g.line([(30, 24), (43, 24)], 3.5)
    return g.done()


def b_vol_mute():
    g = Glyph(); _speaker(g, -1)
    g.line([(31, 18), (42, 30)], 3.5)
    g.line([(31, 30), (42, 18)], 3.5)
    return g.done()


def b_speaker():
    g = Glyph(); _speaker(g, -2)
    g.arc((14, 14, 34, 34), -50, 50, 3.5)
    g.arc((8, 7, 42, 41), -50, 50, 3.5)
    return g.done()


def b_globe():
    g = Glyph()
    g.ellipse((5, 5, 43, 43), outline=GLYPH, width=3.5)
    g.ellipse((15.5, 5, 32.5, 43), outline=GLYPH, width=3)
    g.line([(6, 24), (42, 24)], 3, round_caps=False)
    g.line([(9, 14.5), (39, 14.5)], 2.5, round_caps=False)
    g.line([(9, 33.5), (39, 33.5)], 2.5, round_caps=False)
    return g.done()


def b_screenshot():
    g = Glyph()
    for (x, y, dx, dy) in ((5, 5, 1, 1), (43, 5, -1, 1), (5, 43, 1, -1), (43, 43, -1, -1)):
        g.line([(x, y + 10 * dy), (x, y), (x + 10 * dx, y)], 3.5)
    g.line([(24, 15), (24, 33)], 3.5)
    g.line([(15, 24), (33, 24)], 3.5)
    return g.done()


def b_cursor_click():
    g = Glyph()
    g.poly([(18, 13), (18, 42), (25, 35), (30, 45), (35, 43), (30, 33), (40, 33)])
    g.line([(12, 13), (6, 13)], 3)
    g.line([(13.5, 8.5), (9, 4)], 3)
    g.line([(18, 7), (18, 2.5)], 3)
    g.line([(22.5, 8.5), (27, 4)], 3)
    return g.done()


def b_chart():
    g = Glyph()
    g.rrect((5, 7, 43, 41), 5, outline=GLYPH, width=3.5)
    g.line([(10, 30), (17, 30), (21, 17), (27, 35), (31, 24), (38, 24)], 3.2)
    return g.done()


def b_calculator():
    g = Glyph()
    g.rrect((10, 4, 38, 44), 5, outline=GLYPH, width=3.5)
    g.rrect((15, 9, 33, 17), 2, fill=GLYPH)
    for r in range(3):
        for c in range(3):
            x, y = 15 + c * 7, 22 + r * 7
            g.rrect((x, y, x + 4, y + 4), 1, fill=GLYPH)
    return g.done()


def b_sliders():
    g = Glyph()
    for x, knob in ((12, 30), (24, 16), (36, 26)):
        g.line([(x, 6), (x, 42)], 3)
        g.ellipse((x - 5, knob - 5, x + 5, knob + 5), fill=GLYPH)
    return g.done()


def b_folder():
    g = Glyph()
    g.poly([(5, 12), (5, 40), (43, 40), (43, 16), (22, 16), (18, 10), (7, 10)])
    g.rrect((5, 19, 43, 40), 3, fill=GLYPH)
    return g.done()


def b_lock():
    g = Glyph()
    g.arc((15, 5, 33, 27), 180, 360, 4)
    g.line([(17, 16), (17, 22)], 4, round_caps=False)
    g.line([(31, 16), (31, 22)], 4, round_caps=False)
    g.rrect((10, 21, 38, 43), 4, fill=GLYPH)
    g.ellipse((21, 27, 27, 33), fill=CLEAR)
    g.line([(24, 31), (24, 37)], 3, fill=CLEAR)
    return g.done()


def b_app():
    g = Glyph()
    for r in range(2):
        for c in range(2):
            x, y = 7 + c * 18, 7 + r * 18
            g.rrect((x, y, x + 15, y + 15), 4, fill=GLYPH)
    return g.done()


def b_power():
    g = Glyph()
    g.arc((7, 9, 41, 43), -60, 240, 4)
    g.line([(24, 5), (24, 24)], 4)
    return g.done()


BUILTINS = {
    "mic": b_mic, "mic_off": b_mic_off,
    "headphones": b_headphones, "headphones_off": b_headphones_off,
    "play_pause": b_play_pause, "play": b_play, "next": b_next, "prev": b_prev,
    "vol_up": b_vol_up, "vol_down": b_vol_down, "vol_mute": b_vol_mute, "speaker": b_speaker,
    "globe": b_globe, "screenshot": b_screenshot, "cursor_click": b_cursor_click,
    "chart": b_chart, "calculator": b_calculator, "sliders": b_sliders, "folder": b_folder,
    "lock": b_lock, "app": b_app, "power": b_power,
}

MEDIA_GLYPHS = {
    "playpause": "play_pause", "nexttrack": "next", "prevtrack": "prev", "stop": "app",
    "volumemute": "vol_mute", "volumeup": "vol_up", "volumedown": "vol_down",
}

# a toggle button whose icon is X gets X_off for its ON state unless on_icon is given
AUTO_ON_ICON = {"builtin:mic": "builtin:mic_off", "builtin:headphones": "builtin:headphones_off"}


# =============================================================================
# Icon extraction from .exe / .dll (Win32)
# =============================================================================
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)


class _ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                ("hbmMask", wt.HBITMAP), ("hbmColor", wt.HBITMAP)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


_user32.PrivateExtractIconsW.argtypes = [wt.LPCWSTR, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                         ctypes.POINTER(wt.HICON), ctypes.POINTER(wt.UINT),
                                         wt.UINT, wt.UINT]
_user32.PrivateExtractIconsW.restype = wt.UINT
_user32.GetIconInfo.argtypes = [wt.HICON, ctypes.POINTER(_ICONINFO)]
_user32.DestroyIcon.argtypes = [wt.HICON]
_user32.GetDC.argtypes = [wt.HWND]
_user32.GetDC.restype = wt.HDC
_user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
_gdi32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p,
                             ctypes.POINTER(_BITMAPINFO), wt.UINT]
_gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]


def _bitmap_bgra(hbm, w: int, h: int) -> bytes:
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h          # top-down
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    buf = ctypes.create_string_buffer(w * h * 4)
    hdc = _user32.GetDC(None)
    try:
        if not _gdi32.GetDIBits(hdc, hbm, 0, h, buf, ctypes.byref(bmi), 0):
            raise OSError("GetDIBits failed")
    finally:
        _user32.ReleaseDC(None, hdc)
    return buf.raw


def extract_exe_icon(path: str, index: int = 0, size: int = SIZE) -> Image.Image | None:
    hicon = wt.HICON()
    icon_id = wt.UINT()
    n = _user32.PrivateExtractIconsW(path, index, size, size, ctypes.byref(hicon),
                                     ctypes.byref(icon_id), 1, 0)
    if n in (0, 0xFFFFFFFF) or not hicon:
        return None
    info = _ICONINFO()
    try:
        if not _user32.GetIconInfo(hicon, ctypes.byref(info)) or not info.hbmColor:
            return None
        img = Image.frombuffer("RGBA", (size, size), _bitmap_bgra(info.hbmColor, size, size),
                               "raw", "BGRA", 0, 1).copy()
        if img.getchannel("A").getextrema()[1] == 0:
            # legacy icon without alpha channel: build alpha from the AND mask (white = transparent)
            mask = Image.frombuffer("RGBA", (size, size), _bitmap_bgra(info.hbmMask, size, size),
                                    "raw", "BGRA", 0, 1)
            img.putalpha(mask.convert("L").point(lambda v: 0 if v > 127 else 255))
        return img
    finally:
        if info.hbmColor:
            _gdi32.DeleteObject(info.hbmColor)
        if info.hbmMask:
            _gdi32.DeleteObject(info.hbmMask)
        _user32.DestroyIcon(hicon)


# =============================================================================
# Resolving "auto" icons
# =============================================================================
def resolve_exe(path: str) -> str | None:
    """Expand env vars/globs; find bare names like calc.exe on PATH."""
    p = os.path.expandvars(os.path.expanduser(path.strip().strip('"')))
    if any(c in p for c in "*?["):
        hits = sorted(glob.glob(p), key=os.path.getmtime, reverse=True)
        return hits[0] if hits else None
    if os.path.isabs(p):
        return p if os.path.exists(p) else None
    return shutil.which(p) or (os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), p)
                               if os.path.exists(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), p))
                               else None)


def _command_exe(cmd: str) -> str | None:
    try:
        first = shlex.split(cmd, posix=False)[0].strip('"')
    except (ValueError, IndexError):
        return None
    return resolve_exe(first)


def protocol_handler_exe(url: str) -> str | None:
    scheme = url.split(":", 1)[0].lower()
    try:
        if scheme in ("http", "https"):
            key = rf"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\{scheme}\UserChoice"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                progid = winreg.QueryValueEx(k, "ProgId")[0]
        else:
            progid = scheme
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{progid}\shell\open\command") as k:
            return _command_exe(winreg.QueryValueEx(k, "")[0])
    except OSError:
        return None


def _discord_like(path: str, args) -> str | None:
    """Squirrel apps (Discord, Slack...) launch via Update.exe --processStart X.exe."""
    if os.path.basename(path).lower() != "update.exe":
        return None
    argstr = " ".join(args) if isinstance(args, list) else str(args or "")
    if "--processStart" not in argstr:
        return None
    target = argstr.split("--processStart", 1)[1].split()[0].strip('"')
    return resolve_exe(os.path.join(os.path.dirname(path), "app-*", target))


def auto_icon_spec(action: dict | None) -> str | None:
    if not action:
        return None
    kind = str(action.get("type", "")).lower()
    if kind == "media":
        glyph = MEDIA_GLYPHS.get(str(action.get("key", "")).lower())
        return f"builtin:{glyph}" if glyph else None
    if kind == "launch":
        path = os.path.expandvars(str(action.get("path", "")))
        exe = _discord_like(path, action.get("args")) or resolve_exe(path)
        return f"exe:{exe}" if exe else "builtin:app"
    if kind == "url":
        url = str(action.get("url", ""))
        if url.lower().startswith("ms-settings:"):
            return "builtin:sliders"
        exe = protocol_handler_exe(url)
        return f"exe:{exe}" if exe else "builtin:globe"
    return None


def load_icon_image(spec: str) -> Image.Image | None:
    spec = spec.strip()
    if spec.lower().startswith("builtin:"):
        name = spec.split(":", 1)[1].strip().lower()
        fn = BUILTINS.get(name)
        if not fn:
            raise ValueError(f"unknown builtin icon '{name}' (have: {', '.join(sorted(BUILTINS))})")
        return fn()
    if spec.lower().startswith("exe:"):
        target = spec[4:]
        index = 0
        if "," in target and target.rsplit(",", 1)[1].strip().lstrip("-").isdigit():
            target, idx = target.rsplit(",", 1)
            index = int(idx)
        exe = resolve_exe(target)
        if not exe:
            raise FileNotFoundError(f"icon source not found: {target}")
        img = extract_exe_icon(exe, index)
        if img is None:
            raise ValueError(f"no icon in {exe}")
        return img
    path = Path(os.path.expandvars(spec))
    if not path.is_absolute():
        path = BASE_DIR / path
    img = Image.open(path).convert("RGBA")
    img.thumbnail((SIZE, SIZE), Image.LANCZOS)
    canvas = Image.new("RGBA", (SIZE, SIZE), CLEAR)
    canvas.paste(img, ((SIZE - img.width) // 2, (SIZE - img.height) // 2), img)
    return canvas


# =============================================================================
# Device format
# =============================================================================
def to_device(img: Image.Image) -> bytes:
    """48x48 RGBA -> RGB565 little-endian + alpha byte per pixel (6912 bytes)."""
    img = img.convert("RGBA")
    if img.size != (SIZE, SIZE):
        img = img.resize((SIZE, SIZE), Image.LANCZOS)
    out = bytearray()
    for r, g, b, a in img.getdata():
        if a < 8:
            out += b"\x00\x00\x00"          # canonical transparent pixel -> long RLE runs
            continue
        c = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
        out += bytes((c & 0xFF, c >> 8, a))
    return bytes(out)


def rle_encode(raw: bytes) -> bytes:
    """PackBits over 3-byte pixels: 0x80|(n-1) + pixel = run of n; (n-1) + n pixels = literals."""
    px = [raw[i:i + 3] for i in range(0, len(raw), 3)]
    out = bytearray()
    lit: list[bytes] = []

    def flush():
        while lit:
            chunk = lit[:128]
            del lit[:128]
            out.append(len(chunk) - 1)
            out.extend(b"".join(chunk))

    i, n = 0, len(px)
    while i < n:
        j = i
        while j + 1 < n and px[j + 1] == px[i] and j + 1 - i < 128:
            j += 1
        run = j - i + 1
        if run >= 2:
            flush()
            out.append(0x80 | (run - 1))
            out.extend(px[i])
            i = j + 1
        else:
            lit.append(px[i])
            i += 1
    flush()
    return bytes(out)


def rle_decode(data: bytes) -> bytes:
    out = bytearray()
    p = 0
    while p < len(data):
        h = data[p]; p += 1
        if h & 0x80:
            out.extend(data[p:p + 3] * ((h & 0x7F) + 1)); p += 3
        else:
            cnt = (h + 1) * 3
            out.extend(data[p:p + cnt]); p += cnt
    return bytes(out)


def icon_hash(raw: bytes) -> int:
    return (zlib.crc32(raw) & 0xFFFFFFFF) or 1


class IconStore:
    """Builds and caches device icons; keyed by spec string."""

    def __init__(self):
        self._by_spec: dict[str, tuple[int, Image.Image] | None] = {}
        self.blobs: dict[int, tuple[bytes, bytes]] = {}   # hash -> (raw, rle)
        self.images: dict[int, Image.Image] = {}

    def get(self, spec: str | None) -> int:
        """Returns the icon hash for a spec (0 = no icon). Never raises."""
        if not spec or spec.lower() == "none":
            return 0
        if spec not in self._by_spec:
            try:
                img = load_icon_image(spec)
            except Exception as e:  # noqa: BLE001 - a bad icon must never break the layout
                log.warning("Icon %r failed: %s", spec, e)
                img = None
            if img is None:
                self._by_spec[spec] = None
            else:
                raw = to_device(img)
                h = icon_hash(raw)
                self.blobs[h] = (raw, rle_encode(raw))
                self.images[h] = img
                self._by_spec[spec] = (h, img)
                log.debug("Icon %-60s -> %08x (%d B rle)", spec, h, len(self.blobs[h][1]))
        entry = self._by_spec[spec]
        return entry[0] if entry else 0

    def save_generated(self, names: dict[int, str]) -> None:
        """Writes the icons as PNGs to icons/generated/ for inspection."""
        GENERATED_DIR.mkdir(parents=True, exist_ok=True)
        for old in GENERATED_DIR.glob("*.png"):
            old.unlink()
        for h, name in names.items():
            if h in self.images:
                safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)[:40]
                self.images[h].save(GENERATED_DIR / f"{safe}_{h:08x}.png")
