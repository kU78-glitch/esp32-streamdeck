"""
ESP32 Stream Deck - Windows companion app.

Talks to the ESP32 over USB serial (115200 baud), pushes the layout and icons
from config.json to the device, and runs the configured action when a button
is tapped. Lives in the system tray; run it with `pythonw app.py` for no console.

  python app.py              tray app with a live log in the console
  pythonw app.py             tray app, no console (log: streamdeck.log)
  python app.py --dry-run    log button presses + the action they WOULD run, run nothing
  python app.py --preview    render icons/preview/page_N.png mock-ups of the layout and exit
  python app.py --debug      also log heartbeats and every line sent to the device
"""

from __future__ import annotations

# --- stdlib only up here, so a missing package can still be reported ------------------------
import argparse
import base64
import ctypes
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
from logging.handlers import RotatingFileHandler
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
LOG_PATH = BASE_DIR / "streamdeck.log"
PREVIEW_DIR = BASE_DIR / "icons" / "preview"

log = logging.getLogger("streamdeck")


def setup_logging(debug: bool) -> None:
    log.setLevel(logging.DEBUG if debug else logging.INFO)
    fh = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s [%(threadName)s] %(message)s"))
    log.addHandler(fh)
    if sys.stdout is not None:  # pythonw has no stdout
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
        log.addHandler(sh)

    def excepthook(exc_type, exc, tb):
        log.critical("Unhandled exception:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))

    sys.excepthook = excepthook
    threading.excepthook = lambda a: log.critical(
        "Unhandled exception in thread %s:\n%s", a.thread.name if a.thread else "?",
        "".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)))


def message_box(text: str, error: bool = True) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, "Stream Deck", 0x10 if error else 0x40)


_args = argparse.ArgumentParser(description="ESP32 Stream Deck companion")
_args.add_argument("--dry-run", action="store_true", help="log actions instead of running them")
_args.add_argument("--preview", action="store_true", help="render layout preview PNGs and exit")
_args.add_argument("--debug", action="store_true", help="verbose serial logging")
ARGS = _args.parse_args()
setup_logging(ARGS.debug)

try:
    import pystray
    import serial
    import serial.tools.list_ports
    from PIL import Image, ImageDraw, ImageFont

    import icons
except ImportError as e:
    msg = (f"Missing Python package: {e.name}\n\nThis interpreter:\n{sys.executable}\n\n"
           f"Install the packages for it with:\n\"{sys.executable}\" -m pip install -r "
           f"\"{BASE_DIR / 'requirements.txt'}\"")
    log.critical(msg.replace("\n\n", " | ").replace("\n", " "))
    message_box(msg)
    sys.exit(1)

BAUD = 115200
MAX_PAGES = 6
BTNS_PER_PAGE = 8
HEARTBEAT_S = 2.0
LINK_TIMEOUT_S = 7.0
RETRY_S = 2.0
ICON_CHUNK = 160          # base64 chars per ID: line (multiple of 4)

KNOWN_BRIDGES = {
    (0x1A86, 0x7523), (0x1A86, 0x7522), (0x1A86, 0x5523), (0x1A86, 0x55D4),  # WCH CH340/CH9102
    (0x10C4, 0xEA60),                                                         # SiLabs CP210x
}


# =============================================================================
# Keyboard injection (Win32 keybd_event)
# =============================================================================
user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ulong, ctypes.c_size_t]
user32.keybd_event.restype = None
user32.MapVirtualKeyW.argtypes = [ctypes.c_uint, ctypes.c_uint]
user32.MapVirtualKeyW.restype = ctypes.c_uint

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
INJECT_TAG = 0x5D5D0001   # dwExtraInfo on our events, lets the self-test recognise them

VK = {
    # modifiers: the generic VKs are what most apps (and Discord's keybind matcher) expect
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "windows": 0x5B,
    "lctrl": 0xA2, "rctrl": 0xA3, "lshift": 0xA0, "rshift": 0xA1, "lalt": 0xA4, "ralt": 0xA5,
    # navigation / editing
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "ins": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "printscreen": 0x2C, "prtsc": 0x2C, "pause": 0x13, "capslock": 0x14, "numlock": 0x90,
    "scrolllock": 0x91, "apps": 0x5D, "menu": 0x5D,
    # punctuation (US layout virtual keys)
    "minus": 0xBD, "-": 0xBD, "equals": 0xBB, "=": 0xBB, "plus": 0xBB, "comma": 0xBC, ",": 0xBC,
    "period": 0xBE, ".": 0xBE, "slash": 0xBF, "/": 0xBF, "semicolon": 0xBA, ";": 0xBA,
    "quote": 0xDE, "'": 0xDE, "[": 0xDB, "]": 0xDD, "backslash": 0xDC, "\\": 0xDC,
    "backtick": 0xC0, "`": 0xC0,
    # numpad
    **{f"num{i}": 0x60 + i for i in range(10)},
    "multiply": 0x6A, "add": 0x6B, "subtract": 0x6D, "decimal": 0x6E, "divide": 0x6F,
    # media
    "playpause": 0xB3, "nexttrack": 0xB0, "prevtrack": 0xB1, "stop": 0xB2,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
    "browserback": 0xA6, "browserforward": 0xA7, "browserhome": 0xAC,
}
VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})  # F1..F24

MEDIA_KEYS = {"playpause", "nexttrack", "prevtrack", "stop", "volumemute", "volumeup", "volumedown"}

EXTENDED_VK = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E,
    0x5B, 0x5C, 0x5D, 0x6F, 0x90, 0xA3, 0xA5,
    0xA6, 0xA7, 0xAC, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3,
}


def parse_combo(combo: str) -> list[int]:
    combo = combo.strip()
    tokens = ["plus"] if combo == "+" else [t for t in combo.replace(" ", "").split("+") if t]
    if not tokens:
        raise ValueError("empty key combo")
    vks = []
    for t in tokens:
        t = t.lower()
        if t in VK:
            vks.append(VK[t])
        elif len(t) == 1 and (t.isalpha() or t.isdigit()):
            vks.append(ord(t.upper()))
        else:
            raise ValueError(f"unknown key '{t}' in '{combo}'")
    return vks


def _key_event(vk: int, up: bool) -> None:
    scan = user32.MapVirtualKeyW(vk, 0) & 0xFF
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VK else 0)
    user32.keybd_event(vk, scan, flags, INJECT_TAG)


def send_combo(combo: str, hold: float = 0.05) -> list[int]:
    """Press a combo like 'ctrl+shift+m' or 'win+shift+s'. Returns the VKs sent."""
    vks = parse_combo(combo)
    try:
        for vk in vks:
            _key_event(vk, up=False)
            time.sleep(0.015)
        time.sleep(hold)
    finally:
        for vk in reversed(vks):
            _key_event(vk, up=True)
            time.sleep(0.015)
    return vks


# =============================================================================
# Actions
# =============================================================================
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010


class ActionError(Exception):
    pass


def describe_action(action: dict | None) -> str:
    if not action:
        return "(no action)"
    kind = str(action.get("type", "none")).lower()
    detail = {
        "hotkey": lambda a: a.get("keys"),
        "media": lambda a: a.get("key"),
        "launch": lambda a: f"{a.get('path')} {a.get('args', '')}".strip(),
        "url": lambda a: a.get("url"),
        "command": lambda a: f"[{a.get('shell', 'powershell')}] {a.get('command')}",
        "page": lambda a: f"page {a.get('page')}",
        "multi": lambda a: f"{len(a.get('steps', []))} steps",
    }.get(kind, lambda a: "")(action)
    return f"{kind} {detail}".strip()


def run_action(action: dict | None, deck: "Deck") -> None:
    if not action:
        return
    kind = str(action.get("type", "none")).lower()

    if kind == "none":
        return

    if kind == "hotkey":
        vks = send_combo(action["keys"], float(action.get("hold", 0.05)))
        log.debug("  sent VKs %s", " ".join(f"{v:02X}" for v in vks))

    elif kind == "media":
        key = str(action["key"]).lower()
        if key not in MEDIA_KEYS:
            raise ActionError(f"unknown media key '{key}' (use one of {sorted(MEDIA_KEYS)})")
        send_combo(key)

    elif kind == "launch":
        path = os.path.expandvars(os.path.expanduser(action["path"]))
        args = action.get("args", "")
        if isinstance(args, list):
            args = subprocess.list2cmdline(args)
        if os.path.isabs(path) and not os.path.exists(path):
            raise ActionError(f"not found: {path}")
        cwd = action.get("cwd") or (os.path.dirname(path) if os.path.isabs(path) else None)
        # ShellExecute: handles .exe/.lnk/documents and apps that need elevation (taskmgr)
        os.startfile(path, arguments=args, cwd=cwd)

    elif kind == "url":
        os.startfile(action["url"])  # http(s) and protocols (spotify:, steam://, ms-settings:)

    elif kind == "command":
        cmd = action["command"]
        shell = str(action.get("shell", "powershell")).lower()
        hidden = bool(action.get("hidden", True))
        if shell in ("powershell", "pwsh"):
            argv = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd]
        elif shell == "cmd":
            argv = ["cmd", "/c", cmd]
        else:
            raise ActionError(f"unknown shell '{shell}'")
        proc = subprocess.Popen(argv, cwd=action.get("cwd"),
                                creationflags=CREATE_NO_WINDOW if hidden else CREATE_NEW_CONSOLE)
        log.debug("  started pid %d", proc.pid)

    elif kind == "page":
        deck.goto(int(action["page"]))

    elif kind == "multi":
        delay = float(action.get("delay", 0.1))
        for step in action.get("steps", []):
            run_action(step, deck)
            time.sleep(delay)

    else:
        raise ActionError(f"unknown action type '{kind}'")


# =============================================================================
# Config
# =============================================================================
def _strip_comments(obj):
    if isinstance(obj, dict):
        return {k: _strip_comments(v) for k, v in obj.items() if not str(k).startswith("_")}
    if isinstance(obj, list):
        return [_strip_comments(v) for v in obj]
    return obj


def _color(value, default: str) -> str:
    v = str(value or default).strip().lstrip("#")
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    try:
        int(v, 16)
    except ValueError:
        v = default.lstrip("#")
    return v.upper()[:6].rjust(6, "0")


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        raw = _strip_comments(json.load(f))

    pages = raw.get("pages") or []
    if not pages:
        raise ValueError("config.json has no pages")
    if len(pages) > MAX_PAGES:
        log.warning("Only the first %d pages are used", MAX_PAGES)
        pages = pages[:MAX_PAGES]

    store = icons.IconStore()
    names: dict[int, str] = {}
    norm_pages = []
    for page in pages:
        buttons = list(page.get("buttons") or [])[:BTNS_PER_PAGE]
        buttons += [{}] * (BTNS_PER_PAGE - len(buttons))
        norm_buttons = []
        for b in buttons:
            b = b or {}
            action = b.get("action")
            label = str(b.get("label", ""))
            spec = b.get("icon", "auto")
            if spec in (None, "", "auto"):
                spec = icons.auto_icon_spec(action)
            on_spec = b.get("on_icon") or icons.AUTO_ON_ICON.get(str(spec or "").lower())
            icon_h = store.get(spec)
            on_h = store.get(on_spec) if b.get("toggle") else 0
            for h in (icon_h, on_h):
                if h:
                    names.setdefault(h, label.replace("\n", " ") or "icon")
            norm_buttons.append({
                "label": label,
                "color": _color(b.get("color"), "#3A3F4B"),
                "on_color": _color(b.get("on_color"), "#ED4245"),
                "on_label": str(b.get("on_label", "")),
                "toggle": bool(b.get("toggle", False)),
                "icon": icon_h,
                "on_icon": on_h,
                "icon_spec": spec,
                "action": action,
            })
        norm_pages.append({"name": str(page.get("name", f"P{len(norm_pages) + 1}")),
                           "buttons": norm_buttons})

    try:
        store.save_generated(names)
    except OSError as e:
        log.debug("could not write icons/generated: %s", e)

    return {
        "serial_port": str(raw.get("serial_port", "auto")),
        "pages": norm_pages,
        "icons": store,
    }


def device_text(s: str, max_len: int, allow_colon: bool = True) -> str:
    """ASCII-only (the TFT fonts are ASCII), newline -> '|', clipped to max_len."""
    s = s.replace("\r", "").replace("\n", "|")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = "".join(c for c in s if 32 <= ord(c) < 127)
    if not allow_colon:
        s = s.replace(":", " ")
    return s[:max_len]


# =============================================================================
# Serial link
# =============================================================================
class Deck:
    def __init__(self, app: "App"):
        self.app = app
        self.ser: serial.Serial | None = None
        self.port: str | None = None
        self.fw = "?"
        self.connected = False
        self.write_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.resync_event = threading.Event()
        self.paused = threading.Event()
        self.states: dict[tuple[int, int], bool] = {}
        self.need: list[int] = []
        self._rxbuf = b""
        self._last_rx = 0.0
        self._last_error = ""

    # ---------------------------------------------------------------- I/O
    def send(self, line: str, quiet: bool = False) -> None:
        with self.write_lock:
            if not (self.ser and self.ser.is_open):
                log.debug("TX dropped (not connected): %s", line)
                return
            try:
                self.ser.write((line + "\n").encode("ascii", "replace"))
            except (serial.SerialException, OSError) as e:
                log.warning("TX failed (%s): %s", e, line)
                return
        if not quiet:
            log.debug("TX  %s", line)

    def _read_lines(self) -> list[str]:
        data = self.ser.read(self.ser.in_waiting or 1)  # blocks up to timeout
        if not data:
            return []
        self._last_rx = time.time()
        self._rxbuf += data
        *lines, self._rxbuf = self._rxbuf.split(b"\n")
        out = []
        for ln in lines:
            s = ln.decode("ascii", "replace").strip()
            if not s:
                continue
            if s == "PONG":
                log.debug("RX  %s", s)
            else:
                log.info("RX  %s", s)
            out.append(s)
        return out

    @property
    def icons_supported(self) -> bool:
        return not self.fw.startswith("1.")

    # ---------------------------------------------------------------- commands
    def set_state(self, page: int, btn: int, value: bool) -> None:
        self.states[(page, btn)] = value
        self.send(f"STATE:{page}:{btn}:{1 if value else 0}")

    def clear_states(self) -> None:
        self.states.clear()
        self.send("CLEARSTATES")

    def goto(self, page: int) -> None:
        self.send(f"GOTO:{page}")

    def sync(self) -> None:
        cfg = self.app.config
        pages = cfg["pages"]
        self.need.clear()
        self.send(f"BEGIN:{len(pages)}")
        for pi, page in enumerate(pages):
            self.send(f"PAGE:{pi}:{device_text(page['name'], 9, allow_colon=False)}")
            for bi, b in enumerate(page["buttons"]):
                label = device_text(b["label"], 31)
                on_label = device_text(b["on_label"], 15, allow_colon=False)
                if self.icons_supported:
                    line = "BTN:{}:{}:{}:{}:{}:{:08x}:{:08x}:{}:{}".format(
                        pi, bi, b["color"], b["on_color"], 1 if b["toggle"] else 0,
                        b["icon"], b["on_icon"], on_label, label)
                else:  # firmware 1.x protocol
                    line = "BTN:{}:{}:{}:{}:{}:{}:{}".format(
                        pi, bi, b["color"], b["on_color"], 1 if b["toggle"] else 0, on_label, label)
                self.send(line)
                time.sleep(0.004)  # be gentle with the ESP32 RX buffer
        self.send("END")
        self.states = {k: v for k, v in self.states.items()
                       if k[0] < len(pages) and pages[k[0]]["buttons"][k[1]]["toggle"]}
        for (p, b), v in self.states.items():
            if v:
                self.send(f"STATE:{p}:{b}:1")
        log.info("Layout sent (%d pages, firmware %s%s)", len(pages), self.fw,
                 "" if self.icons_supported else " - no icon support, flash firmware 2.x")

    def _upload_icon(self, h: int, idx: int, total: int) -> None:
        blob = self.app.config["icons"].blobs.get(h)
        if not blob:
            log.warning("Device asked for unknown icon %08x", h)
            return
        raw, rle = blob
        b64 = base64.b64encode(rle).decode("ascii")
        t0 = time.time()
        self.send(f"ICON:{h:08x}:{len(raw)}:{len(rle)}")
        for i in range(0, len(b64), ICON_CHUNK):
            self.send("ID:" + b64[i:i + ICON_CHUNK], quiet=True)
        self.send("IEND")
        deadline = time.time() + 5
        while time.time() < deadline and not self.stop_event.is_set():
            for line in self._read_lines():
                if line == f"OK:ICON:{h:08x}":
                    log.info("Icon %d/%d %08x uploaded (%d B, %.2fs)", idx, total, h, len(rle),
                             time.time() - t0)
                    return
                if line.startswith(f"ERR:ICON:{h:08x}"):
                    log.warning("Icon %08x rejected by device: %s", h, line)
                    return
                self._handle(line)
        log.warning("Icon %08x: no confirmation from device", h)

    # ---------------------------------------------------------------- connection
    def candidate_ports(self) -> list[str]:
        wanted = self.app.config.get("serial_port", "auto")
        if wanted and wanted.lower() != "auto":
            return [wanted]
        ports = list(serial.tools.list_ports.comports())
        known = [p.device for p in ports if (p.vid, p.pid) in KNOWN_BRIDGES]
        named = [p.device for p in ports
                 if p.device not in known and any(s in (p.description or "").upper()
                                                  for s in ("CH340", "CH910", "CP210", "USB-SERIAL"))]
        return known + named

    def _open(self, port: str) -> serial.Serial:
        s = serial.Serial()
        s.port = port
        s.baudrate = BAUD
        s.timeout = 0.1
        s.write_timeout = 2
        s.dtr = False  # keep the ESP32 auto-reset circuit idle when opening
        s.rts = False
        s.open()
        return s

    def _handshake(self, timeout: float = 6.0) -> bool:
        deadline = time.time() + timeout
        last_ask = 0.0
        while time.time() < deadline and not self.stop_event.is_set():
            if time.time() - last_ask > 0.7:
                self.send("HELLO?")
                last_ask = time.time()
            for line in self._read_lines():
                if line.startswith(("HELLO:STREAMDECK", "BOOT:STREAMDECK")):
                    self.fw = line.split(":")[2] if line.count(":") >= 2 else "?"
                    return True
        return False

    def _session(self, port: str) -> None:
        log.info("Opening %s ...", port)
        self.ser = self._open(port)
        self._rxbuf = b""
        if not self._handshake():
            raise serial.SerialException(f"{port}: opened, but no Stream Deck answered within 6 s")

        time.sleep(0.15)
        self.ser.reset_input_buffer()     # drop duplicate HELLO replies to our repeated asks
        self._rxbuf = b""
        self.port = port
        self.connected = True
        self._last_error = ""
        self.app.on_link_change()
        self.sync()
        last_ping = time.time()
        self._last_rx = time.time()

        while not self.stop_event.is_set() and not self.paused.is_set():
            if self.resync_event.is_set():
                self.resync_event.clear()
                self.sync()
            done = 0
            while self.need and not self.stop_event.is_set():
                h = self.need.pop(0)          # NEED: lines may keep arriving during uploads
                done += 1
                self._upload_icon(h, done, done + len(self.need))
            if time.time() - last_ping > HEARTBEAT_S:
                self.send("PING", quiet=True)
                last_ping = time.time()
            for line in self._read_lines():
                self._handle(line)
            if time.time() - self._last_rx > LINK_TIMEOUT_S:
                raise serial.SerialException("device stopped responding")

    def _handle(self, line: str) -> None:
        if line.startswith("PRESS:"):
            try:
                _, p, b = line.split(":")
                self.app.on_press(int(p), int(b))
            except ValueError:
                log.warning("Malformed PRESS line: %r", line)
        elif line.startswith("NEED:"):
            try:
                h = int(line[5:], 16)
            except ValueError:
                return
            if h not in self.need:
                self.need.append(h)
        elif line.startswith("BOOT:STREAMDECK"):
            log.info("Device rebooted - resyncing")
            self.fw = line.split(":")[2] if line.count(":") >= 2 else self.fw
            self.resync_event.set()
        elif line.startswith("ERR"):
            log.warning("Device reported an error: %s", line)

    def _close(self) -> None:
        with self.write_lock:
            if self.ser:
                try:
                    self.ser.close()
                except Exception:  # noqa: BLE001
                    pass
            self.ser = None
        if self.connected:
            self.connected = False
            self.port = None
            self.app.on_link_change()

    def run(self) -> None:
        log.info("Serial worker started")
        while not self.stop_event.is_set():
            try:
                if self.paused.is_set():
                    self.stop_event.wait(0.5)
                    continue
                ports = self.candidate_ports()
                if not ports:
                    self._note_error("No CH340/CP210x serial port found - is the deck plugged in?")
                for port in ports:
                    if self.stop_event.is_set() or self.paused.is_set():
                        break
                    try:
                        self._session(port)
                    except (serial.SerialException, OSError) as e:
                        if self.connected:
                            log.warning("Disconnected from %s: %s", port, e)
                        else:
                            hint = ""
                            if "PermissionError" in repr(e) or "Access is denied" in str(e):
                                hint = " (port busy - close Arduino IDE's Serial Monitor)"
                            self._note_error(f"{port}: {e}{hint}")
                    finally:
                        self._close()
            except Exception:  # noqa: BLE001 - never let the serial worker die
                log.exception("Serial worker error")
                self._close()
            self.stop_event.wait(RETRY_S)
        self._close()

    def _note_error(self, msg: str) -> None:
        """Log connection problems once (not every 2 s)."""
        if msg != self._last_error:
            log.warning(msg)
            self._last_error = msg


# =============================================================================
# Layout preview (approximates the firmware's drawing)
# =============================================================================
def render_preview(config: dict) -> list[Path]:
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    W, H, GAP, NAV_H = 480, 320, 8, 46
    bw = (W - GAP * 5) // 4
    bh = (H - NAV_H - GAP * 3) // 2
    bg, nav, tab, tab_text, accent = (13, 15, 21), (20, 23, 31), (30, 34, 45), (140, 148, 166), (88, 166, 255)
    try:
        font = ImageFont.truetype("arialbd.ttf", 15)
        small = ImageFont.truetype("arialbd.ttf", 9)
    except OSError:
        font = small = ImageFont.load_default()

    def blend(a, c, base):
        return tuple(int(base[i] + (c[i] - base[i]) * a / 255) for i in range(3))

    def hexrgb(h):
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))

    store = config["icons"]
    out = []
    pages = config["pages"]
    for pi, page in enumerate(pages):
        for on_state in (False, True):
            if on_state and not any(b["toggle"] for b in page["buttons"]):
                continue
            img = Image.new("RGB", (W, H), bg)
            d = ImageDraw.Draw(img)
            for i, b in enumerate(page["buttons"]):
                x = GAP + (i % 4) * (bw + GAP)
                y = GAP + (i // 4) * (bh + GAP)
                if not b["label"] and not b["icon"]:
                    d.rounded_rectangle((x, y, x + bw - 1, y + bh - 1), 14, outline=(34, 38, 50), width=1)
                    continue
                on = on_state and b["toggle"]
                col = hexrgb(b["on_color"] if on else b["color"])
                fill = blend(170 if on else 48, col, bg)
                border = blend(200, (255, 255, 255), col) if on else col
                d.rounded_rectangle((x, y, x + bw - 1, y + bh - 1), 14, fill=fill, outline=border, width=2)
                if b["toggle"]:
                    bx, by = x + bw - 35, y + 6
                    d.rounded_rectangle((bx, by, bx + 28, by + 13), 6,
                                        fill=(255, 255, 255) if on else (55, 60, 74))
                    d.text((bx + 14, by + 7), "ON" if on else "OFF", anchor="mm", font=small,
                           fill=col if on else tab_text)
                h = b["on_icon"] if on and b["on_icon"] else b["icon"]
                label = (b["on_label"] if on and b["on_label"] else b["label"]).replace("|", "\n")
                if h and h in store.images:
                    ic = store.images[h]
                    iy = y + 20 if label else y + (bh - 48) // 2
                    img.paste(ic, (x + (bw - 48) // 2, iy), ic)
                    if label:
                        d.multiline_text((x + bw / 2, y + 70 + (bh - 74) / 2), label, anchor="mm",
                                         align="center", font=font, fill=(236, 239, 245), spacing=4)
                else:
                    d.multiline_text((x + bw / 2, y + bh / 2), label, anchor="mm", align="center",
                                     font=font, fill=(236, 239, 245), spacing=4)
            y0 = H - NAV_H
            d.rectangle((0, y0, W, H), fill=nav)
            d.line((0, y0, W, y0), fill=(38, 43, 56))
            n = len(pages)
            tw = (W - 2 * GAP - 24 - GAP * (n - 1)) // n
            for ti, p in enumerate(pages):
                tx = GAP + ti * (tw + GAP)
                active = ti == pi
                d.rounded_rectangle((tx, y0 + 5, tx + tw, y0 + 41), 10, fill=accent if active else tab)
                d.text((tx + tw / 2, y0 + 23), device_text(p["name"], 9), anchor="mm", font=font,
                       fill=bg if active else tab_text)
            d.ellipse((W - 25, H - 28, W - 15, H - 18), fill=(46, 204, 113))
            path = PREVIEW_DIR / f"page_{pi + 1}{'_on' if on_state else ''}.png"
            img.save(path)
            out.append(path)
    return out


# =============================================================================
# Tray app
# =============================================================================
def make_icon(connected: bool) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 62, 62), radius=12, fill=(20, 23, 31, 255))
    colors = [(88, 101, 242), (29, 185, 84), (243, 156, 18), (102, 192, 244)]
    for i, c in enumerate(colors):
        x = 10 + (i % 2) * 24
        y = 10 + (i // 2) * 24
        d.rounded_rectangle((x, y, x + 20, y + 20), radius=5, fill=c + (255,))
    dot = (46, 204, 113) if connected else (120, 126, 140)
    d.ellipse((44, 44, 60, 60), fill=dot + (255,), outline=(20, 23, 31, 255), width=2)
    return img


class App:
    def __init__(self, dry_run: bool = False):
        self.dry_run = dry_run
        self.config = load_config()
        self._config_mtime = CONFIG_PATH.stat().st_mtime
        self.deck = Deck(self)
        self.jobs: queue.Queue = queue.Queue()
        self.icon = pystray.Icon(
            "esp32-streamdeck",
            make_icon(False),
            "Stream Deck - searching...",
            menu=pystray.Menu(
                pystray.MenuItem(lambda _: self.status_text(), None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Reload Config", self.menu_reload, default=True),
                pystray.MenuItem("Edit Config", lambda: os.startfile(CONFIG_PATH)),
                pystray.MenuItem("Reset Toggle States", lambda: self.deck.clear_states()),
                pystray.MenuItem("Recalibrate Touch", lambda: self.deck.send("CALIBRATE"),
                                 enabled=lambda _: self.deck.connected),
                pystray.MenuItem("Release COM Port (for flashing)", self.menu_pause,
                                 checked=lambda _: self.deck.paused.is_set()),
                pystray.MenuItem("Open Log", lambda: os.startfile(LOG_PATH)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Exit", self.menu_exit),
            ),
        )

    # ---------------------------------------------------------------- status
    def status_text(self) -> str:
        if self.deck.paused.is_set():
            return "Paused - COM port released"
        if self.deck.connected:
            return f"Connected on {self.deck.port} (fw {self.deck.fw})"
        return "Searching for device..."

    def on_link_change(self) -> None:
        log.info("Status: %s", self.status_text())
        try:
            self.icon.icon = make_icon(self.deck.connected)
            self.icon.title = f"Stream Deck - {self.status_text()}"
            self.icon.update_menu()
        except Exception as e:  # noqa: BLE001 - tray glitches must not break the link
            log.debug("tray update failed: %s", e)

    def notify(self, msg: str) -> None:
        try:
            self.icon.notify(msg, "Stream Deck")
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- presses
    def on_press(self, page: int, btn: int) -> None:
        try:
            b = self.config["pages"][page]["buttons"][btn]
        except IndexError:
            log.warning("PRESS %d:%d does not match any configured button", page, btn)
            return
        label = b["label"].replace("\n", " ")
        if b["toggle"]:
            new = not self.deck.states.get((page, btn), False)
            self.deck.set_state(page, btn, new)
            log.info("Toggle %d:%d '%s' -> %s", page, btn, label, "ON" if new else "OFF")
        self.jobs.put((page, btn, label, b["action"]))

    def _action_worker(self) -> None:
        while True:
            job = self.jobs.get()
            if job is None:
                return
            page, btn, label, action = job
            what = describe_action(action)
            if self.dry_run:
                log.info("ACTION %d:%d '%s' -> %s  [dry-run, not executed]", page, btn, label, what)
                continue
            log.info("ACTION %d:%d '%s' -> %s", page, btn, label, what)
            t0 = time.perf_counter()
            try:
                run_action(action, self.deck)
                log.info("  done in %.0f ms", (time.perf_counter() - t0) * 1000)
            except (ActionError, KeyError, ValueError, OSError) as e:
                log.error("  FAILED: %s: %s", type(e).__name__, e)
                self.notify(f"'{label}' failed: {e}")
            except Exception:  # noqa: BLE001
                log.exception("  FAILED with unexpected error")
                self.notify(f"'{label}' failed - see log")

    # ---------------------------------------------------------------- config
    def reload_config(self, quiet: bool = False) -> None:
        try:
            self.config = load_config()
            self._config_mtime = CONFIG_PATH.stat().st_mtime
        except (OSError, ValueError, json.JSONDecodeError) as e:
            log.error("config.json error - keeping old layout: %s", e)
            self.notify(f"config.json error - keeping old layout:\n{e}")
            return
        log.info("Config reloaded")
        self.deck.resync_event.set()
        if not quiet:
            self.notify("Config reloaded")

    def _config_watcher(self) -> None:
        while not self.deck.stop_event.wait(1.0):
            try:
                mtime = CONFIG_PATH.stat().st_mtime
            except OSError:
                continue
            if mtime != self._config_mtime:
                self._config_mtime = mtime
                time.sleep(0.3)
                self.reload_config(quiet=True)

    # ---------------------------------------------------------------- menu
    def menu_reload(self, *_):
        self.reload_config()

    def menu_pause(self, *_):
        if self.deck.paused.is_set():
            self.deck.paused.clear()
        else:
            self.deck.paused.set()
        self.on_link_change()

    def menu_exit(self, *_):
        log.info("Exiting")
        self.deck.stop_event.set()
        self.jobs.put(None)
        self.icon.stop()

    # ---------------------------------------------------------------- run
    def _start_workers(self, icon) -> None:
        icon.visible = True
        threading.Thread(target=self.deck.run, name="serial", daemon=True).start()
        threading.Thread(target=self._action_worker, name="actions", daemon=True).start()
        threading.Thread(target=self._config_watcher, name="config", daemon=True).start()

    def run(self) -> None:
        self.icon.run(setup=self._start_workers)


def single_instance() -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    single_instance.handle = kernel32.CreateMutexW(None, False, "Local\\ESP32StreamDeckCompanion")
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def main() -> None:
    if ARGS.preview:
        cfg = load_config()
        for p in render_preview(cfg):
            print(p)
        return
    if not single_instance():
        log.warning("Another instance is already running (check the tray) - exiting")
        if sys.stdout is None:
            message_box("Stream Deck is already running (see the system tray).", error=False)
        return
    log.info("=" * 60)
    log.info("Stream Deck companion starting - Python %s (%s)", sys.version.split()[0], sys.executable)
    try:
        app = App(dry_run=ARGS.dry_run)
    except Exception as e:  # noqa: BLE001
        log.exception("Startup failed")
        message_box(f"Stream Deck failed to start:\n{e}")
        return
    log.info("Config: %s%s", CONFIG_PATH, "  [DRY RUN - actions are only logged]" if ARGS.dry_run else "")
    app.run()


if __name__ == "__main__":
    main()
