"""
Self-test for the Stream Deck actions - no device needed.

  python selftest.py              check every button in config.json:
                                    hotkey/media: inject the keys through the app's real sender and
                                    verify Windows receives them (a keyboard hook captures AND
                                    swallows them, so nothing actually gets muted/paused)
                                    launch/url: verify the target exists / has a handler
  python selftest.py --run 2:5    really execute one button (page:button, 1-based)
"""

import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading
import time

_argv = sys.argv[1:]
sys.argv = [sys.argv[0]]          # app.py parses its own CLI flags on import
import app                        # noqa: E402
import icons                      # noqa: E402

WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP, WM_QUIT = 0x100, 0x101, 0x104, 0x105, 0x12
LLKHF_INJECTED = 0x10

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.SetWindowsHookExW.restype = wt.HHOOK
user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
kernel32.GetModuleHandleW.restype = wt.HMODULE


class KeyCapture:
    """Records (and blocks) key events injected by the app; real typing passes through."""

    def __init__(self):
        self.events: list[tuple[str, int, bool]] = []
        self._ready = threading.Event()
        self._tid = 0
        self._proc = HOOKPROC(self._hook)
        threading.Thread(target=self._loop, daemon=True).start()
        if not self._ready.wait(3):
            raise RuntimeError("could not install keyboard hook")

    def _hook(self, code, wparam, lparam):
        if code == 0:
            k = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if k.dwExtraInfo == app.INJECT_TAG:
                up = wparam in (WM_KEYUP, WM_SYSKEYUP)
                self.events.append(("up" if up else "down", k.vkCode, bool(k.flags & LLKHF_INJECTED)))
                return 1  # swallow: the test must not mute Discord / pause music
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _loop(self):
        self._tid = kernel32.GetCurrentThreadId()
        hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc, kernel32.GetModuleHandleW(None), 0)
        if not hook:
            return
        self._ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass
        user32.UnhookWindowsHookEx(hook)

    def stop(self):
        user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)


# generic modifiers are reported by the LL hook as their left/right variant
GENERIC = {0x11: (0x11, 0xA2), 0x10: (0x10, 0xA0), 0x12: (0x12, 0xA4)}


def vk_matches(sent: int, seen: int) -> bool:
    return seen in GENERIC.get(sent, (sent,))


def flatten(action):
    if not action:
        return []
    if str(action.get("type")).lower() == "multi":
        return [s for st in action.get("steps", []) for s in flatten(st)]
    return [action]


def check_keys(cap: KeyCapture, action: dict) -> tuple[bool, str]:
    keys = action["keys"] if action["type"] == "hotkey" else action["key"]
    expected = app.parse_combo(keys)
    cap.events.clear()
    app.run_action(action, None)
    time.sleep(0.25)
    downs = [vk for kind, vk, _ in cap.events if kind == "down"]
    ups = [vk for kind, vk, _ in cap.events if kind == "up"]
    injected = all(inj for *_, inj in cap.events)
    ok = (len(downs) == len(expected) and len(ups) == len(expected)
          and all(vk_matches(e, d) for e, d in zip(expected, downs))
          and all(vk_matches(e, u) for e, u in zip(reversed(expected), ups)) and injected)
    seen = " ".join(f"{v:02X}" for v in downs)
    return ok, f"sent {keys!r} -> Windows saw down [{seen}], {len(ups)} up"


def check_target(action: dict) -> tuple[bool, str]:
    kind = action["type"]
    if kind == "launch":
        path = os.path.expandvars(action["path"])
        exe = icons.resolve_exe(path)
        return bool(exe), f"{path} -> {exe or 'NOT FOUND'}"
    if kind == "url":
        url = action["url"]
        if url.startswith("ms-settings:"):
            return True, f"{url} (built into Windows)"
        exe = icons.protocol_handler_exe(url)
        return bool(exe), f"{url} -> handler {exe or 'NONE REGISTERED'}"
    return True, kind


def main():
    cfg = app.load_config()
    pages = cfg["pages"]

    if _argv[:1] == ["--run"] and len(_argv) > 1:
        p, b = (int(x) - 1 for x in _argv[1].split(":"))
        btn = pages[p]["buttons"][b]
        print(f"Running {p + 1}:{b + 1} '{btn['label']}' -> {app.describe_action(btn['action'])}")
        app.run_action(btn["action"], None)
        print("OK")
        return

    cap = KeyCapture()
    failures = 0
    try:
        for pi, page in enumerate(pages):
            print(f"\n== Page {pi + 1}: {page['name']}")
            for bi, btn in enumerate(page["buttons"]):
                name = btn["label"].replace("\n", " ") or "(empty)"
                icon = f"icon {btn['icon']:08x}" if btn["icon"] else "no icon"
                steps = flatten(btn["action"])
                if not steps:
                    print(f"  {bi + 1}. {name:12s} -")
                    continue
                for st in steps:
                    try:
                        if st["type"] in ("hotkey", "media"):
                            ok, detail = check_keys(cap, st)
                        else:
                            ok, detail = check_target(st)
                    except Exception as e:  # noqa: BLE001
                        ok, detail = False, f"{type(e).__name__}: {e}"
                    failures += not ok
                    print(f"  {bi + 1}. {name:12s} {'PASS' if ok else 'FAIL'}  {st['type']:7s} {detail}  [{icon}]")
    finally:
        cap.stop()
    print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
