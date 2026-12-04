# ESP32 USB Stream Deck

```
StreamDeck/
├─ firmware/
│  └─ streamdeck/
│     ├─ streamdeck.ino      ESP32 sketch, firmware 2.0 (open this in Arduino IDE)
│     └─ deck_types.h        shared structs (must stay next to the .ino)
├─ companion/
│  ├─ app.py                 Windows tray app
│  ├─ icons.py               icon drawing / .exe icon extraction / device format
│  ├─ selftest.py            checks every button's action without the device
│  ├─ config.json            pages, labels, colours, icons, actions (edit me)
│  ├─ requirements.txt
│  ├─ icons/                 put your own PNGs here
│  │  ├─ generated/          every icon currently in use, as PNG (rewritten on each load)
│  │  └─ preview/            page mock-ups from `python app.py --preview`
│  └─ streamdeck.log         created at runtime
└─ README.md
```

## 1. Flash the ESP32

1. Arduino IDE: board **ESP32 Dev Module**, library **TFT_eSPI** with your `User_Setup.h`
   (`ILI9488_DRIVER`, your pins, `LOAD_GLCD` + `LOAD_GFXFF` enabled).
2. Tools > **Partition Scheme**: keep the default (*4MB with spiffs*) or any scheme with an FS
   partition. Icons are cached there (LittleFS, formatted automatically on first boot).
3. Open `firmware/streamdeck/streamdeck.ino` and upload.
4. First boot runs touch calibration. To recalibrate later, **hold the screen during the boot
   splash**, or use tray > **Recalibrate Touch**.

> The companion app holds the COM port. Before uploading new firmware, use
> tray > **Release COM Port (for flashing)** (or Exit), then untick it afterwards.

## 2. Companion app

This PC has **two Pythons** (Microsoft Store 3.13 and python.org 3.13); both now have the packages.
If you ever add another one, install for *that* interpreter:

```powershell
python -m pip install -r requirements.txt     # pyserial, pystray, Pillow
```

```powershell
cd $env:USERPROFILE\Documents\StreamDeck\companion
python app.py            # tray app + live log in this console (best for testing)
pythonw app.py           # tray app, no console
python app.py --dry-run  # log presses and the action they WOULD run, run nothing
python app.py --debug    # also log every line sent to the device and the heartbeats
python app.py --preview  # write icons/preview/page_N.png and exit
python selftest.py       # verify every button's action (keys are captured, not delivered)
python selftest.py --run 3:6   # really run one button (page:button, 1-based)
```

If a package is missing, `app.py` now shows a message box naming the interpreter and the exact
`pip` command, instead of silently exiting.

**Start with Windows**, by putting a shortcut in the Startup folder:

```powershell
$s=(New-Object -ComObject WScript.Shell).CreateShortcut("$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\StreamDeck.lnk"); $s.TargetPath=(Get-Command pythonw).Source; $s.Arguments='"'+"$env:USERPROFILE\Documents\StreamDeck\companion\app.py"+'"'; $s.WorkingDirectory="$env:USERPROFILE\Documents\StreamDeck\companion"; $s.Save()
```

### What the log shows

```
RX  PRESS:0:2                                  every line from the device (PONG only with --debug)
ACTION 0:2 'Play/Pause' -> media playpause     what runs for it
  done in 63 ms                                or:  FAILED: ActionError: not found: C:\...
Icon 3/18 3dfb7255 uploaded (2232 B, 0.34s)
```

## 3. Discord keybinds (required for the Mute/Deafen buttons)

Discord > User Settings > **Keybinds** > **Add a Keybind**:
- **Toggle Mute** = `Ctrl+Shift+Alt+M`
- **Toggle Deafen** = `Ctrl+Shift+Alt+D`

These must be *Keybinds* entries, which are global. Discord's built-in `Ctrl+Shift+M` / `Ctrl+Shift+D`
are in-app shortcuts that only work while the Discord window is focused. That's why the deck uses
the Alt variants, which can't collide with them. When recording a keybind you can press the keys
or simply tap the deck button.

The ON/OFF indicator flips on each press; it can't read Discord's real state, so muting from
inside Discord makes it drift. Tray > **Reset Toggle States** sets them all to OFF.

## config.json

Saving the file reloads it and pushes the layout (and any new icons) to the device automatically.

| field      | meaning |
|------------|---------|
| `label`    | short text under the icon (about 10 chars); `\n` or `|` breaks the line |
| `icon`     | `auto` (default), `builtin:<name>`, `exe:<path>[,index]`, `icons/x.png`, or `none` |
| `on_icon`  | icon while a toggle is ON (`mic` → `mic_off`, `headphones` → `headphones_off` are automatic) |
| `color`    | `#RRGGBB` border/fill accent |
| `toggle`   | `true` adds an ON/OFF pill; `on_label` / `on_color` are used while ON |
| `action`   | see below; `{}` = empty slot |

**`auto` icons:** media keys get a glyph; `launch` buttons get the program's own icon (Discord's
`Update.exe --processStart` is followed to the real `Discord.exe`); `url` buttons get the icon
of the default browser or the protocol handler (`spotify:` → Spotify); `ms-settings:` gets sliders.

**Built-in glyphs:** mic, mic_off, headphones, headphones_off, play_pause, play, next, prev,
vol_up, vol_down, vol_mute, speaker, globe, screenshot, cursor_click, chart, calculator, sliders,
folder, lock, app, power.

Action types: `hotkey` (`keys`), `media` (`key`: playpause, nexttrack, prevtrack, volumemute,
volumeup, volumedown, stop), `launch` (`path`, optional `args`, env vars work), `url` (any URL
or protocol), `command` (`command`, `shell`: powershell/pwsh/cmd, `hidden`), `page` (jump to
page N), `multi` (`steps` list).

Up to 6 pages × 8 buttons. Page names of about 6 characters or fewer fit the tabs.

### How icons get to the device

Each icon is 48×48 RGB565 + 8-bit alpha (6912 bytes), RLE-compressed to about 2 KB and named by its
CRC32. After a layout sync the ESP32 replies `NEED:<hash>` only for icons it doesn't have; the
app uploads those (about 0.3 s each), the ESP32 checks the CRC and stores them in LittleFS. On every
later connect nothing is re-sent. All icons in use are also kept in RAM, so page switches never
touch flash. Icons no longer used are deleted from flash automatically.

## Serial protocol (115200 baud, newline-terminated)

| direction | line |
|-----------|------|
| ESP → PC  | `BOOT:STREAMDECK:<ver>`, `HELLO:STREAMDECK:<ver>`, `PONG`, `PRESS:<page>:<btn>`, `PAGE:<page>`, `NEED:<hash>`, `OK:SYNC`, `OK:ICON:<hash>`, `ERR:...` |
| PC → ESP  | `HELLO?`, `PING`, `BEGIN:<n>`, `PAGE:<p>:<name>`, `BTN:<p>:<b>:<RRGGBB>:<RRGGBB on>:<0/1>:<icon>:<on icon>:<on label>:<label>`, `END`, `STATE:<p>:<b>:<0/1>`, `CLEARSTATES`, `GOTO:<p>`, `CALIBRATE`, `ICON:<hash>:<rawlen>:<rlelen>`, `ID:<base64>`, `IEND` |

The app still talks to firmware 1.x (text-only layout) if you haven't reflashed.

## Troubleshooting

- **Buttons highlight but nothing happens on the PC**: the app isn't running or can't open the
  port. Run `python app.py` in a console and watch for `RX  PRESS:...` lines. `Access is denied` on
  COM4 means another program (Arduino IDE Serial Monitor) has the port.
- **Discord mute/deafen does nothing**: the keybinds in section 3 aren't set in Discord.
- **Touch is offset or mirrored**: recalibrate (hold the screen at boot).
- **An icon shows as an empty outline**: it hasn't been uploaded yet, or its source failed. The log
  shows `Icon '...' failed: ...`.
- **Hotkeys don't work in a game or admin app**: Windows blocks input injected into elevated
  windows from a non-elevated process. Run `app.py` as administrator if you need that.
