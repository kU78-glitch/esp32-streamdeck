# ESP32 USB Stream Deck

> [!IMPORTANT]
> 🚧 **Work in progress.** The deck works and is used every day, but the project isn't finished yet.
> The 3D-printed case still has to be made, and the firmware, companion app and docs may still change.

A DIY touchscreen macro pad: an ESP32 and a 3.5" 480×320 SPI touch display, connected to a Windows
PC over USB serial. Each button gets a real app icon or a drawn glyph and runs a hotkey, media key,
app launch, URL or shell command. Three pages of 8 buttons, switched with the tabs at the bottom.

![The deck showing the MAIN page](images/page-main.jpg)

| MEDIA page | APPS page |
|:---:|:---:|
| ![MEDIA page](images/page-media.jpg) | ![APPS page](images/page-apps.jpg) |

## Hardware

### Parts

| Part | Notes | Price | Link |
|------|-------|------:|------|
| 3.5" SPI TFT touch display, **ILI9488** driver + **XPT2046** resistive touch, 480×320 | the red board with a 14-pin header and an SD slot (SD slot unused); comes with a stylus | ~€15 | [Amazon.de](https://www.amazon.de/dp/B0G2C3NWFD) |
| **ESP32 Dev Module** (ESP-WROOM-32, CH340 USB-serial, USB-C) | 30-pin DevKit layout; sold as a pack of 2, one is a spare | ~€12 (pack of 2) | [Amazon.de](https://www.amazon.de/dp/B0DHRV7784) |
| Hook-up wire, **28 AWG silicone** | thin and flexible, easy to route on the back of the display; any thin wire works | a few € | [AliExpress](https://www.aliexpress.com/item/1005009017260144.html) |
| USB-C data cable | must carry data, not just power | — | |
| | | **≈ €27 + wire** | |

Plus a soldering iron, solder, and optionally double-sided tape or hot glue to mount the ESP32.

### Build

![ESP32 mounted on the back of the display](images/wiring-back.jpg)

> [!WARNING]
> **If you mount the ESP32 on the back of the display like this, make sure NONE of its pins or
> solder joints touch the SD card slot, or any pad or trace on the display board.** The SD slot's
> metal shell and the exposed pads on the back of the display will short the ESP32's pins, and the
> screen just shows **solid white**. Trim the ESP32's pins short, and put insulation (Kapton tape,
> electrical tape or a thin piece of plastic/foam tape) between the ESP32 and the display PCB
> *before* fixing it in place. Check again after soldering. A white screen that worked a minute ago
> almost always means something is touching.

The ESP32 sits flat on the back of the display PCB, next to the SD slot, with its USB-C port at the
bottom edge. The display's pin header is wired directly to the ESP32 pins with short lengths of
28 AWG wire. No breadboard or extra PCB is needed: 12 wires in total (MOSI and SCK each run to two
header pins, one for the display and one for the touch controller).

### Wiring

| Display pin | ESP32 pin | Function |
|-------------|-----------|----------|
| VCC | **VIN (5V)** | power, from USB. This board has an onboard 3.3V regulator, so 5V is fine |
| GND | GND | common ground |
| LED | **3V3** | backlight, always on |
| CS | GPIO 15 | display chip select |
| RESET | GPIO 4 | display reset |
| DC/RS | GPIO 2 | data / command |
| SDI (MOSI) | GPIO 23 | SPI data out, shared with T_DIN |
| SCK | GPIO 18 | SPI clock, shared with T_CLK |
| **SDO (MISO)** | **not connected** | leave it free, see note below |
| T_CLK | GPIO 18 | touch clock (shared) |
| T_CS | GPIO 21 | touch chip select |
| T_DIN | GPIO 23 | touch data in (shared) |
| T_DO | GPIO 19 | touch data out = the only device on MISO |
| T_IRQ | not connected | touch is polled |

```
 ESP32 DevKit                         3.5" ILI9488 + XPT2046
 ┌────────────┐                       ┌──────────────────────┐
 │ VIN (5V)   ├──────────────────────►│ VCC                  │
 │ GND        ├──────────────────────►│ GND                  │
 │ 3V3        ├──────────────────────►│ LED                  │
 │ GPIO 15    ├──────────────────────►│ CS                   │
 │ GPIO 4     ├──────────────────────►│ RESET                │
 │ GPIO 2     ├──────────────────────►│ DC/RS                │
 │ GPIO 23    ├───────────┬──────────►│ SDI (MOSI)           │
 │            │           └──────────►│ T_DIN                │
 │ GPIO 18    ├───────────┬──────────►│ SCK                  │
 │            │           └──────────►│ T_CLK                │
 │ GPIO 19    │◄──────────────────────┤ T_DO                 │
 │ GPIO 21    ├──────────────────────►│ T_CS                 │
 │            │              (n.c.)   │ SDO (MISO)  T_IRQ    │
 └────────────┘                       └──────────────────────┘
```

> **Why SDO stays disconnected:** the ILI9488 does not release the MISO line when its CS is high,
> so sharing MISO with the touch controller corrupts touch readings. The firmware never reads from
> the display, so only the XPT2046's T_DO goes to GPIO 19.

### `TFT_eSPI` setup

In `Arduino/libraries/TFT_eSPI/User_Setup.h`, the active lines are:

```cpp
#define ILI9488_DRIVER
#define TFT_MISO 19      // goes to T_DO only
#define TFT_MOSI 23
#define TFT_SCLK 18
#define TFT_CS   15
#define TFT_DC    2
#define TFT_RST   4
#define TOUCH_CS 21
#define LOAD_GLCD
#define LOAD_FONT2
#define LOAD_GFXFF
#define SMOOTH_FONT
#define SPI_FREQUENCY       27000000
#define SPI_READ_FREQUENCY  20000000
#define SPI_TOUCH_FREQUENCY  2500000
```

### Case

> [!NOTE]
> **A 3D-printed case is still to come.** I haven't had time to design one yet; for now the deck
> runs as a bare board. STL files will be added here when it's done. If you design your own,
> leave room for the ESP32 on the back and an opening for the USB-C port at the bottom edge.

## Project layout

```
StreamDeck/
├─ firmware/
│  └─ streamdeck/
│     ├─ streamdeck.ino      ESP32 sketch, firmware 2.0 (open this in Arduino IDE)
│     └─ deck_types.h        shared structs (must stay next to the .ino)
├─ images/                  photos for this README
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

Needs Python 3.10+ on Windows. If you have more than one Python installed, install the packages
for the interpreter that will run `app.py`:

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

## 4. Change the layout and your apps

Everything on the deck (pages, buttons, apps, icons, colours) comes from one file:
**`companion/config.json`**. You don't need to touch the firmware or reflash anything.

1. Open it: right-click the tray icon → **Edit Config**, or open `companion/config.json` in any text
   editor (Notepad, VS Code...).
2. Change what you want (recipes below).
3. **Save.** The deck updates within about a second; new icons are sent automatically.

If you make a typo, a tray notification says what's wrong and the deck keeps its old layout until
you fix it and save again.

### How the file maps to the screen

```
"pages": [                         tabs, left to right  (MAIN | MEDIA | APPS), max 6
  { "name": "MAIN",
    "buttons": [                   8 buttons per page:
      { ...button 1... },            ┌───┬───┬───┬───┐
      { ...button 2... },            │ 1 │ 2 │ 3 │ 4 │
      ...                            ├───┼───┼───┼───┤
      { ...button 8... }             │ 5 │ 6 │ 7 │ 8 │
    ]                                └───┴───┴───┴───┘
  },
  { "name": "MEDIA", "buttons": [ ... ] }
]
```

Every button looks like this:

```json
{
  "label": "Steam",
  "color": "#66C0F4",
  "action": { "type": "launch", "path": "C:\\Program Files (x86)\\Steam\\steam.exe" }
}
```

`label` is the text under the icon (keep it short, about 10 characters), `color` is the border
colour, and `action` is what happens when you tap it. The icon is picked automatically.

### Recipes

**Make a button open a different app**

1. Find the app's `.exe`. Easiest way: Start menu → right-click the app → **Open file location** →
   right-click the shortcut → **Properties** → copy the **Target** field.
2. Paste it as the `path`, and **double every backslash** (`\` → `\\`). JSON requires this.

```json
{ "label": "OBS", "color": "#7B68EE",
  "action": { "type": "launch", "path": "C:\\Program Files\\obs-studio\\bin\\64bit\\obs64.exe" } }
```

The button gets that app's real icon automatically. You can use `%LOCALAPPDATA%`, `%APPDATA%`
and so on in paths, e.g. `"%LOCALAPPDATA%\\Programs\\MyApp\\MyApp.exe"`.

**Apps from the Microsoft Store (no `.exe` you can find)**: get their ID in PowerShell with
`Get-StartApps | Out-GridView`, then launch them through Explorer:

```json
{ "label": "Xbox", "color": "#107C10", "icon": "builtin:app",
  "action": { "type": "launch", "path": "explorer.exe", "args": "shell:AppsFolder\\Microsoft.GamingApp_8wekyb3d8bbwe!Microsoft.Xbox.App" } }
```

**Open a website**

```json
{ "label": "YouTube", "color": "#FF0000",
  "action": { "type": "url", "url": "https://www.youtube.com" } }
```

**Press a keyboard shortcut**

```json
{ "label": "Copy", "color": "#3498DB", "icon": "builtin:app",
  "action": { "type": "hotkey", "keys": "ctrl+c" } }
```

Keys are joined with `+`: `ctrl`, `shift`, `alt`, `win`, letters, numbers, `f1`–`f24`, `enter`,
`esc`, `tab`, `space`, `up`/`down`/`left`/`right`, `printscreen`...

**Run a command or script**

```json
{ "label": "Lock PC", "color": "#95A5A6", "icon": "builtin:lock",
  "action": { "type": "command", "command": "rundll32.exe user32.dll,LockWorkStation" } }
```

**Move or swap buttons**: cut a whole `{ ... }` block and paste it in a different position in the
list. An empty slot is just `{}`. Every page needs exactly 8 entries for the layout to stay put
(missing ones are treated as empty).

**Add a page**: copy a whole page block (`{ "name": ..., "buttons": [...] }`), paste it after the
last one with a comma in between, and give it a new short `name` (about 6 characters fits a tab).
Up to 6 pages.

**Use your own icon**: put a PNG (square, ideally 48×48 or larger with a transparent background)
in `companion/icons/` and point the button at it: `"icon": "icons/myicon.png"`. Or use one of the
built-in glyphs, e.g. `"icon": "builtin:globe"` (full list below).

### Check your changes

```powershell
python app.py --preview    # draws every page to companion/icons/preview/ - see it before you save
python selftest.py         # checks every button: apps exist, shortcuts are valid
```

Common mistakes: a missing comma between two buttons, a comma after the *last* button in a list,
or single backslashes in a path.

## config.json reference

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

- **Screen is solid white**: almost always a short. Check that no ESP32 pin or solder joint touches
  the SD card slot or the display PCB (see the warning in [Build](#build)), then check the CS, DC
  and RESET wires and the `User_Setup.h` pins.

- **Buttons highlight but nothing happens on the PC**: the app isn't running or can't open the
  port. Run `python app.py` in a console and watch for `RX  PRESS:...` lines. `Access is denied` on
  COM4 means another program (Arduino IDE Serial Monitor) has the port.
- **Discord mute/deafen does nothing**: the keybinds in section 3 aren't set in Discord.
- **Touch is offset or mirrored**: recalibrate (hold the screen at boot).
- **An icon shows as an empty outline**: it hasn't been uploaded yet, or its source failed. The log
  shows `Icon '...' failed: ...`.
- **Hotkeys don't work in a game or admin app**: Windows blocks input injected into elevated
  windows from a non-elevated process. Run `app.py` as administrator if you need that.
