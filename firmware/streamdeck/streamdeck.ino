/*
  ESP32 USB-Serial Stream Deck  -  firmware 2.0 (icons)
  -----------------------------------------------------
  Hardware : ESP32 Dev Module (CH340), 3.5" ILI9488 480x320 SPI TFT, XPT2046 touch
  Library  : TFT_eSPI (Bodmer) - pins configured in TFT_eSPI/User_Setup.h
             (TFT_MISO 19, MOSI 23, SCLK 18, CS 15, DC 2, RST 4, TOUCH_CS 21)
             User_Setup.h must have LOAD_GLCD and LOAD_GFXFF enabled (default).
  Board    : Tools > Partition Scheme: any scheme with a SPIFFS/FS partition
             (the default "4MB with spiffs" is fine). Icons are cached there.

  Serial protocol (115200 baud, one command per line, '\n' terminated)
  ---------------------------------------------------------------------
  ESP32 -> PC
    BOOT:STREAMDECK:<fw>           sent once after power-up / reset
    HELLO:STREAMDECK:<fw>          reply to HELLO?
    PONG                           reply to PING (heartbeat)
    PRESS:<page>:<btn>             button tapped (page 0-based, btn 0-7)
    PAGE:<page>                    user switched page on the device
    NEED:<hash>                    after END: icon not cached, please upload
    OK:SYNC                        layout received and applied
    OK:ICON:<hash> / ERR:ICON:<hash>:<why>
    ERR:<text>                     malformed command

  PC -> ESP32
    PING | HELLO? | CLEARSTATES | CALIBRATE
    BEGIN:<numPages>
    PAGE:<p>:<name>
    BTN:<p>:<b>:<RRGGBB>:<RRGGBB on>:<toggle 0|1>:<icon hash>:<on icon hash>:<on label>:<label>
                                   hashes are 8 hex digits, 0 = none. label is the rest of the
                                   line ('|' = line break)
    END                            apply + persist layout, redraw, report NEED: lines
    STATE:<p>:<b>:<0|1>            set toggle indicator
    GOTO:<p>                       show page p
    ICON:<hash>:<rawlen>:<rlelen>  start an icon upload
    ID:<base64>                    icon data chunk (RLE-compressed)
    IEND                           finish upload; verified against <hash> (CRC32)
*/

#include <Arduino.h>
#include <SPI.h>
#include <TFT_eSPI.h>
#include <Preferences.h>
#include <LittleFS.h>
#include "mbedtls/base64.h"
#include "deck_types.h"

using fs::File;

#define FW_VERSION      "2.0"
#define SERIAL_BAUD     115200

// ---------------------------------------------------------------- layout
#define SCREEN_W        480
#define SCREEN_H        320
#define GAP             8
#define NAV_H           46
#define BTN_RADIUS      14
#define STATUS_W        24      // space at the right of the nav bar for the link dot
#define ICON_TOP        20      // icon offset from the button's top edge
#define LABEL_TOP       (ICON_TOP + ICON_H + 2)

// ---------------------------------------------------------------- touch timing
#define TOUCH_THRESHOLD 600
#define RELEASE_MS      60
#define DEBOUNCE_MS     120
#define MIN_FLASH_MS    90
#define LINK_TIMEOUT_MS 6000

// ---------------------------------------------------------------- icon cache
#define ICON_SLOTS      48
#define HEAP_RESERVE    40000   // keep this much heap free when growing the RAM cache

#define CFG_MAGIC       0x53440200UL   // bump when DeckCfg layout changes

// ---------------------------------------------------------------- colours
const uint16_t C_BG        = rgb(13, 15, 21);
const uint16_t C_NAV       = rgb(20, 23, 31);
const uint16_t C_LINE      = rgb(38, 43, 56);
const uint16_t C_TAB       = rgb(30, 34, 45);
const uint16_t C_TAB_TEXT  = rgb(140, 148, 166);
const uint16_t C_ACCENT    = rgb(88, 166, 255);
const uint16_t C_TEXT      = rgb(236, 239, 245);
const uint16_t C_EMPTY     = rgb(34, 38, 50);
const uint16_t C_BADGE_OFF = rgb(55, 60, 74);
const uint16_t C_OK        = rgb(46, 204, 113);
const uint16_t C_OFFLINE   = rgb(90, 96, 110);

// ---------------------------------------------------------------- state
TFT_eSPI    tft;
Preferences prefs;

DeckCfg cfg;
DeckCfg staging;
bool    syncing = false;
bool    btnState[MAX_PAGES][BTNS_PER_PAGE];
uint8_t curPage = 0;

uint16_t calData[5];

bool     touchActive  = false;
HitKind  hitKind      = HIT_NONE;
uint8_t  hitIndex     = 0;
uint32_t lastTouchMs  = 0;
uint32_t pressStartMs = 0;
uint32_t releaseMs    = 0;

uint32_t lastRxMs  = 0;
bool     linkShown = false;
bool     everRx    = false;

// icons
bool     fsOk = false;
IconSlot iconSlots[ICON_SLOTS];
uint32_t iconTick = 0;
uint16_t iconPixels[ICON_PX];              // blended frame pushed to the display

// icon upload
bool     upActive = false;
uint32_t upHash = 0;
size_t   upRleLen = 0, upPos = 0;
uint8_t  upRle[ICON_RLE_MAX];
uint8_t  upRaw[ICON_BYTES];

// ================================================================= helpers
static void copyStr(char *dst, const char *src, size_t cap) {
  strncpy(dst, src, cap - 1);
  dst[cap - 1] = 0;
}

static uint16_t hexTo565(const char *hex) {
  uint32_t v = strtoul(hex, nullptr, 16);
  return rgb((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF);
}

static uint8_t luma565(uint16_t c) {
  uint8_t r = ((c >> 11) & 0x1F) << 3;
  uint8_t g = ((c >> 5) & 0x3F) << 2;
  uint8_t b = (c & 0x1F) << 3;
  return (uint8_t)((r * 299 + g * 587 + b * 114) / 1000);
}

static int splitFields(char *s, char **out, int maxFields) {
  int n = 0;
  out[n++] = s;
  while (n < maxFields) {
    char *c = strchr(out[n - 1], ':');
    if (!c) break;
    *c = 0;
    out[n++] = c + 1;
  }
  return n;
}

static uint32_t crc32(const uint8_t *d, size_t n) {       // same as Python zlib.crc32
  uint32_t c = 0xFFFFFFFF;
  while (n--) {
    c ^= *d++;
    for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320 & (0 - (c & 1)));
  }
  return ~c;
}

// ================================================================= icon cache
static void iconPath(uint32_t h, char *out) {
  snprintf(out, 20, "/i/%08lx.bin", (unsigned long)h);
}

static IconSlot *findSlot(uint32_t h) {
  for (auto &s : iconSlots)
    if (s.data && s.hash == h) return &s;
  return nullptr;
}

// A slot to (re)use: a free allocated one, a newly allocated one if heap allows, else LRU.
static IconSlot *grabSlot() {
  IconSlot *empty = nullptr, *lru = nullptr;
  for (auto &s : iconSlots) {
    if (!s.data) { if (!empty) empty = &s; continue; }
    if (s.hash == 0) return &s;
    if (!lru || s.lastUse < lru->lastUse) lru = &s;
  }
  if (empty && ESP.getFreeHeap() > ICON_BYTES + HEAP_RESERVE) {
    empty->data = (uint8_t *)malloc(ICON_BYTES);
    if (empty->data) { empty->hash = 0; return empty; }
  }
  return lru;
}

static bool iconOnFlash(uint32_t h) {
  if (!fsOk) return false;
  char path[20];
  iconPath(h, path);
  return LittleFS.exists(path);
}

static const uint8_t *getIcon(uint32_t h) {
  if (!h) return nullptr;
  IconSlot *s = findSlot(h);
  if (!s) {
    if (!iconOnFlash(h)) return nullptr;
    char path[20];
    iconPath(h, path);
    File f = LittleFS.open(path, "r");
    if (!f) return nullptr;
    s = grabSlot();
    if (!s) { f.close(); return nullptr; }
    s->hash = 0;
    size_t n = f.read(s->data, ICON_BYTES);
    f.close();
    if (n != ICON_BYTES) return nullptr;
    s->hash = h;
  }
  s->lastUse = ++iconTick;
  return s->data;
}

static void storeIcon(uint32_t h, const uint8_t *data) {
  IconSlot *s = findSlot(h);
  if (!s) s = grabSlot();
  if (s) {
    memcpy(s->data, data, ICON_BYTES);
    s->hash = h;
    s->lastUse = ++iconTick;
  }
  if (fsOk) {
    char path[20];
    iconPath(h, path);
    File f = LittleFS.open(path, "w");
    if (f) { f.write(data, ICON_BYTES); f.close(); }
  }
}

// Loads every icon the layout uses into RAM (as far as the heap allows) -> instant page switches.
static void preloadIcons() {
  for (uint8_t p = 0; p < cfg.numPages; p++)
    for (uint8_t b = 0; b < BTNS_PER_PAGE; b++) {
      getIcon(cfg.page[p].btn[b].icon);
      getIcon(cfg.page[p].btn[b].onIcon);
    }
}

static bool iconReferenced(uint32_t h) {
  for (uint8_t p = 0; p < cfg.numPages; p++)
    for (uint8_t b = 0; b < BTNS_PER_PAGE; b++)
      if (cfg.page[p].btn[b].icon == h || cfg.page[p].btn[b].onIcon == h) return true;
  return false;
}

// Deletes cached icon files no longer used by the layout.
static void pruneIconFiles() {
  if (!fsOk) return;
  uint32_t doomed[64];
  int n = 0;
  File dir = LittleFS.open("/i");
  if (!dir || !dir.isDirectory()) return;
  for (File f = dir.openNextFile(); f && n < 64; f = dir.openNextFile()) {
    const char *name = strrchr(f.name(), '/');
    name = name ? name + 1 : f.name();
    uint32_t h = strtoul(name, nullptr, 16);
    f.close();
    if (h && !iconReferenced(h)) doomed[n++] = h;
  }
  dir.close();
  for (int i = 0; i < n; i++) {
    char path[20];
    iconPath(doomed[i], path);
    LittleFS.remove(path);
    IconSlot *s = findSlot(doomed[i]);
    if (s) s->hash = 0;
  }
}

// PackBits over 3-byte pixels. Returns bytes written to out.
static size_t rleDecode(const uint8_t *in, size_t inLen, uint8_t *out, size_t outCap) {
  size_t ip = 0, op = 0;
  while (ip < inLen) {
    uint8_t h = in[ip++];
    if (h & 0x80) {
      size_t cnt = (h & 0x7F) + 1;
      if (ip + 3 > inLen || op + cnt * 3 > outCap) return 0;
      for (size_t i = 0; i < cnt; i++) { memcpy(out + op, in + ip, 3); op += 3; }
      ip += 3;
    } else {
      size_t bytes = (size_t)(h + 1) * 3;
      if (ip + bytes > inLen || op + bytes > outCap) return 0;
      memcpy(out + op, in + ip, bytes);
      ip += bytes;
      op += bytes;
    }
  }
  return op;
}

// ================================================================= persistence
static void setButton(DeckCfg &d, uint8_t p, uint8_t b, const char *label, uint32_t color,
                      bool toggle = false, const char *onLabel = "", uint32_t onColor = 0xED4245) {
  ButtonCfg &bt = d.page[p].btn[b];
  copyStr(bt.label, label, LABEL_LEN);
  copyStr(bt.onLabel, onLabel, ONLABEL_LEN);
  bt.color   = rgb(color >> 16, color >> 8, color);
  bt.onColor = rgb(onColor >> 16, onColor >> 8, onColor);
  bt.toggle  = toggle;
  bt.icon = bt.onIcon = 0;
}

// Text-only fallback shown before the PC has ever synced.
static void loadDefaults() {
  memset(&cfg, 0, sizeof(cfg));
  cfg.magic = CFG_MAGIC;
  cfg.numPages = 3;
  copyStr(cfg.page[0].name, "MAIN", PAGENAME_LEN);
  copyStr(cfg.page[1].name, "MEDIA", PAGENAME_LEN);
  copyStr(cfg.page[2].name, "APPS", PAGENAME_LEN);

  setButton(cfg, 0, 0, "Discord|Mute", 0x5865F2, true, "MUTED");
  setButton(cfg, 0, 1, "Discord|Deafen", 0x5865F2, true, "DEAFENED");
  setButton(cfg, 0, 2, "Play|Pause", 0x1DB954);
  setButton(cfg, 0, 3, "Next|Track", 0x1DB954);
  setButton(cfg, 0, 4, "Prev|Track", 0x1DB954);
  setButton(cfg, 0, 5, "Volume|Mute", 0xF39C12);
  setButton(cfg, 0, 6, "Steam", 0x66C0F4);
  setButton(cfg, 0, 7, "AutoClick", 0xA569BD);

  setButton(cfg, 1, 0, "Vol +", 0x3498DB);
  setButton(cfg, 1, 1, "Vol -", 0x3498DB);
  setButton(cfg, 1, 2, "Mute", 0xF39C12);
  setButton(cfg, 1, 3, "Play|Pause", 0x1DB954);
  setButton(cfg, 1, 4, "Prev", 0x1DB954);
  setButton(cfg, 1, 5, "Next", 0x1DB954);
  setButton(cfg, 1, 6, "Spotify", 0x1ED760);
  setButton(cfg, 1, 7, "Sound", 0x7F8C8D);

  setButton(cfg, 2, 0, "Steam", 0x66C0F4);
  setButton(cfg, 2, 1, "AutoClick", 0xA569BD);
  setButton(cfg, 2, 2, "Discord", 0x5865F2);
  setButton(cfg, 2, 3, "Browser", 0xE67E22);
  setButton(cfg, 2, 4, "Task|Manager", 0x16A085);
  setButton(cfg, 2, 5, "Calculator", 0x95A5A6);
  setButton(cfg, 2, 6, "Screenshot", 0xE84393);
  setButton(cfg, 2, 7, "Explorer", 0xF1C40F);
}

static void loadConfig() {
  prefs.begin("deck", true);
  bool ok = prefs.getBytesLength("cfg") == sizeof(DeckCfg) &&
            prefs.getBytes("cfg", &cfg, sizeof(DeckCfg)) == sizeof(DeckCfg) &&
            cfg.magic == CFG_MAGIC && cfg.numPages >= 1 && cfg.numPages <= MAX_PAGES;
  prefs.end();
  if (!ok) loadDefaults();
}

static void saveConfigIfChanged(const DeckCfg &old) {
  if (memcmp(&old, &cfg, sizeof(DeckCfg)) == 0) return;
  prefs.begin("deck", false);
  prefs.putBytes("cfg", &cfg, sizeof(DeckCfg));
  prefs.end();
}

static bool loadCalibration() {
  prefs.begin("touch", true);
  bool ok = prefs.getBool("valid", false) &&
            prefs.getBytes("cal", calData, sizeof(calData)) == sizeof(calData);
  prefs.end();
  return ok;
}

static void saveCalibration() {
  prefs.begin("touch", false);
  prefs.putBytes("cal", calData, sizeof(calData));
  prefs.putBool("valid", true);
  prefs.end();
}

// ================================================================= geometry
static void btnRect(uint8_t i, int16_t &x, int16_t &y, int16_t &w, int16_t &h) {
  w = (SCREEN_W - GAP * (GRID_COLS + 1)) / GRID_COLS;               // 110
  h = (SCREEN_H - NAV_H - GAP * (GRID_ROWS + 1)) / GRID_ROWS;        // 125
  x = GAP + (i % GRID_COLS) * (w + GAP);
  y = GAP + (i / GRID_COLS) * (h + GAP);
}

static void tabRect(uint8_t i, int16_t &x, int16_t &y, int16_t &w, int16_t &h) {
  uint8_t n = cfg.numPages;
  int16_t area = SCREEN_W - 2 * GAP - STATUS_W;
  w = (area - GAP * (n - 1)) / n;
  h = NAV_H - 10;
  x = GAP + i * (w + GAP);
  y = SCREEN_H - NAV_H + 5;
}

// ================================================================= drawing
static void drawIcon(const uint8_t *data, int16_t x, int16_t y, uint16_t bg) {
  for (int i = 0; i < ICON_PX; i++) {
    const uint8_t *p = data + i * 3;
    uint8_t a = p[2];
    uint16_t c = p[0] | (p[1] << 8);
    iconPixels[i] = a == 255 ? c : a == 0 ? bg : tft.alphaBlend(a, c, bg);
  }
  tft.setSwapBytes(true);
  tft.pushImage(x, y, ICON_W, ICON_H, iconPixels);
  tft.setSwapBytes(false);
}

static void drawLabel(const char *text, int16_t x, int16_t y, int16_t w, int16_t h,
                      uint16_t color, uint8_t maxLines) {
  tft.setFreeFont(&FreeSansBold9pt7b);
  tft.setTextColor(color);
  tft.setTextDatum(MC_DATUM);

  const int16_t maxW = w - 12;
  String lines[3];
  uint8_t n = 0;
  if (maxLines > 3) maxLines = 3;

  String src(text);
  int start = 0;
  while (n < maxLines) {
    int bar = src.indexOf('|', start);
    bool last = bar < 0;
    String seg = src.substring(start, last ? src.length() : bar);
    seg.trim();

    String cur;
    int p = 0;
    while (p <= (int)seg.length() && n < maxLines) {
      int sp = seg.indexOf(' ', p);
      if (sp < 0) sp = seg.length();
      String word = seg.substring(p, sp);
      p = sp + 1;
      if (word.length() == 0) { if (sp >= (int)seg.length()) break; continue; }
      String trial = cur.length() ? cur + " " + word : word;
      if (cur.length() == 0 || tft.textWidth(trial) <= maxW) {
        cur = trial;
      } else {
        lines[n++] = cur;
        cur = word;
      }
      if (sp >= (int)seg.length()) break;
    }
    if (n < maxLines && cur.length()) lines[n++] = cur;

    if (last) break;
    start = bar + 1;
  }

  const int16_t lineH = 20;
  int16_t y0 = y + h / 2 - (n * lineH) / 2 + lineH / 2;
  for (uint8_t i = 0; i < n; i++) {
    if (tft.textWidth(lines[i]) > maxW) {          // too wide: small font
      tft.setTextFont(2);
      tft.drawString(lines[i], x + w / 2, y0 + i * lineH);
      tft.setFreeFont(&FreeSansBold9pt7b);
    } else {
      tft.drawString(lines[i], x + w / 2, y0 + i * lineH);
    }
  }
}

static bool slotEmpty(const ButtonCfg &b) {
  return b.label[0] == 0 && b.icon == 0;
}

static void drawButton(uint8_t i, bool pressed) {
  const ButtonCfg &b = cfg.page[curPage].btn[i];
  int16_t x, y, w, h;
  btnRect(i, x, y, w, h);

  if (slotEmpty(b)) {
    tft.fillRoundRect(x, y, w, h, BTN_RADIUS, C_BG);
    tft.drawRoundRect(x, y, w, h, BTN_RADIUS, C_EMPTY);
    return;
  }

  bool on = b.toggle && btnState[curPage][i];
  uint16_t accent = on ? b.onColor : b.color;
  uint16_t fill, border, text;

  if (pressed) {
    fill   = accent;
    border = TFT_WHITE;
    text   = luma565(accent) > 150 ? TFT_BLACK : TFT_WHITE;
  } else if (on) {
    fill   = tft.alphaBlend(170, accent, C_BG);
    border = tft.alphaBlend(200, TFT_WHITE, accent);
    text   = TFT_WHITE;
  } else {
    fill   = tft.alphaBlend(48, accent, C_BG);
    border = accent;
    text   = C_TEXT;
  }

  tft.fillRoundRect(x, y, w, h, BTN_RADIUS, fill);
  tft.drawRoundRect(x, y, w, h, BTN_RADIUS, border);
  tft.drawRoundRect(x + 1, y + 1, w - 2, h - 2, BTN_RADIUS - 1, border);

  if (b.toggle) {                                // ON/OFF pill, top-right
    int16_t bw = 28, bh = 13, bx = x + w - bw - 7, by = y + 6;
    tft.fillRoundRect(bx, by, bw, bh, 6, on ? TFT_WHITE : C_BADGE_OFF);
    tft.setTextFont(1);
    tft.setTextDatum(MC_DATUM);
    tft.setTextColor(on ? accent : C_TAB_TEXT);
    tft.drawString(on ? "ON" : "OFF", bx + bw / 2, by + bh / 2 + 1);
  }

  uint32_t iconHash = (on && b.onIcon) ? b.onIcon : b.icon;
  const char *lbl = (on && b.onLabel[0]) ? b.onLabel : b.label;

  if (iconHash) {
    bool hasLabel = lbl[0] != 0;
    int16_t ix = x + (w - ICON_W) / 2;
    int16_t iy = hasLabel ? y + ICON_TOP : y + (h - ICON_H) / 2;
    const uint8_t *data = getIcon(iconHash);
    if (data) drawIcon(data, ix, iy, fill);
    else      tft.drawRoundRect(ix + 8, iy + 8, ICON_W - 16, ICON_H - 16, 6, border);  // not uploaded yet
    if (hasLabel) drawLabel(lbl, x, y + LABEL_TOP, w, h - LABEL_TOP - 4, text, 2);
  } else {
    drawLabel(lbl, x, y, w, h, text, 3);
  }
}

static void drawStatusDot() {
  bool linked = everRx && (millis() - lastRxMs < LINK_TIMEOUT_MS);
  int16_t cx = SCREEN_W - GAP - STATUS_W / 2 + 2;
  int16_t cy = SCREEN_H - NAV_H / 2;
  tft.fillCircle(cx, cy, 7, C_NAV);
  tft.fillCircle(cx, cy, 5, linked ? C_OK : C_OFFLINE);
  linkShown = linked;
}

static void drawNav() {
  int16_t y0 = SCREEN_H - NAV_H;
  tft.fillRect(0, y0, SCREEN_W, NAV_H, C_NAV);
  tft.drawFastHLine(0, y0, SCREEN_W, C_LINE);

  for (uint8_t i = 0; i < cfg.numPages; i++) {
    int16_t x, y, w, h;
    tabRect(i, x, y, w, h);
    bool active = (i == curPage);
    tft.fillRoundRect(x, y, w, h, 10, active ? C_ACCENT : C_TAB);
    tft.setFreeFont(&FreeSansBold9pt7b);
    tft.setTextDatum(MC_DATUM);
    tft.setTextColor(active ? C_BG : C_TAB_TEXT);
    tft.drawString(cfg.page[i].name, x + w / 2, y + h / 2);
  }
  drawStatusDot();
}

static void drawGrid() {
  tft.fillRect(0, 0, SCREEN_W, SCREEN_H - NAV_H, C_BG);
  for (uint8_t i = 0; i < BTNS_PER_PAGE; i++) drawButton(i, false);
}

static void drawAll() {
  drawGrid();
  drawNav();
}

static void showPage(uint8_t p, bool notifyPc) {
  if (p >= cfg.numPages) return;
  curPage = p;
  drawAll();
  if (notifyPc) { Serial.print("PAGE:"); Serial.println(p); }
}

// Redraws buttons on the visible page that use icon h.
static void redrawIconUsers(uint32_t h) {
  for (uint8_t i = 0; i < BTNS_PER_PAGE; i++) {
    const ButtonCfg &b = cfg.page[curPage].btn[i];
    if (b.icon == h || b.onIcon == h) {
      bool held = touchActive && hitKind == HIT_BTN && hitIndex == i;
      drawButton(i, held);
    }
  }
}

// ================================================================= calibration
static void centerText(const char *s, int16_t y, uint16_t color) {
  tft.setFreeFont(&FreeSansBold9pt7b);
  tft.setTextDatum(MC_DATUM);
  tft.setTextColor(color, C_BG);
  tft.drawString(s, SCREEN_W / 2, y);
}

static void runCalibration() {
  tft.fillScreen(C_BG);
  centerText("Touch calibration", SCREEN_H / 2 - 30, C_ACCENT);
  centerText("Tap the arrow in each corner", SCREEN_H / 2, C_TEXT);
  delay(1500);
  tft.fillScreen(C_BG);
  tft.calibrateTouch(calData, C_ACCENT, C_BG, 16);
  saveCalibration();
  tft.setTouch(calData);

  tft.fillScreen(C_BG);
  centerText("Calibration saved", SCREEN_H / 2, C_OK);
  delay(800);
  touchActive = false;
  releaseMs = millis();
}

static bool splashWantsCalibration(bool haveCal) {
  tft.fillScreen(C_BG);
  tft.setFreeFont(&FreeSansBold18pt7b);
  tft.setTextDatum(MC_DATUM);
  tft.setTextColor(C_TEXT, C_BG);
  tft.drawString("STREAM DECK", SCREEN_W / 2, SCREEN_H / 2 - 40);
  centerText(haveCal ? "Hold screen to recalibrate touch" : "First boot - calibration follows",
             SCREEN_H / 2 + 10, C_TAB_TEXT);

  const int16_t bx = 90, by = SCREEN_H / 2 + 50, bw = SCREEN_W - 180, bh = 8;
  tft.fillRoundRect(bx, by, bw, bh, 4, C_TAB);

  const uint32_t total = 1800, holdNeeded = 900;
  uint32_t t0 = millis(), heldSince = 0;
  while (millis() - t0 < total) {
    uint32_t el = millis() - t0;
    tft.fillRoundRect(bx, by, (int32_t)bw * el / total, bh, 4, C_ACCENT);

    if (tft.getTouchRawZ() > 400) {
      if (!heldSince) heldSince = millis();
      if (millis() - heldSince > holdNeeded) {
        centerText("  Release to calibrate...  ", SCREEN_H / 2 + 10, C_ACCENT);
        while (tft.getTouchRawZ() > 400) delay(10);
        return true;
      }
    } else {
      heldSince = 0;
    }
    delay(15);
  }
  return false;
}

// ================================================================= serial protocol
static void reportNeededIcons() {
  uint32_t seen[BTNS_PER_PAGE * MAX_PAGES * 2];
  int n = 0;
  for (uint8_t p = 0; p < cfg.numPages; p++)
    for (uint8_t b = 0; b < BTNS_PER_PAGE; b++) {
      uint32_t hs[2] = { cfg.page[p].btn[b].icon, cfg.page[p].btn[b].onIcon };
      for (uint32_t h : hs) {
        if (!h) continue;
        bool dup = false;
        for (int i = 0; i < n; i++) if (seen[i] == h) { dup = true; break; }
        if (dup) continue;
        seen[n++] = h;
        if (!findSlot(h) && !iconOnFlash(h)) Serial.printf("NEED:%08lx\n", (unsigned long)h);
      }
    }
}

static void handleIconData(const char *b64) {
  if (!upActive) return;
  size_t olen = 0;
  int rc = mbedtls_base64_decode(upRle + upPos, sizeof(upRle) - upPos, &olen,
                                 (const unsigned char *)b64, strlen(b64));
  if (rc != 0) {
    upActive = false;
    Serial.printf("ERR:ICON:%08lx:base64\n", (unsigned long)upHash);
    return;
  }
  upPos += olen;
}

static void finishIcon() {
  if (!upActive) return;
  upActive = false;
  const char *why = nullptr;
  if (upPos != upRleLen) why = "length";
  else if (rleDecode(upRle, upRleLen, upRaw, ICON_BYTES) != ICON_BYTES) why = "rle";
  else {
    uint32_t c = crc32(upRaw, ICON_BYTES);
    if (!c) c = 1;
    if (c != upHash) why = "crc";
  }
  if (why) {
    Serial.printf("ERR:ICON:%08lx:%s\n", (unsigned long)upHash, why);
    return;
  }
  storeIcon(upHash, upRaw);
  Serial.printf("OK:ICON:%08lx\n", (unsigned long)upHash);
  redrawIconUsers(upHash);
}

static void handleLine(char *line) {
  lastRxMs = millis();
  everRx = true;

  // hot path during icon uploads
  if (line[0] == 'I' && line[1] == 'D' && line[2] == ':') { handleIconData(line + 3); return; }
  if (!strcmp(line, "IEND"))        { finishIcon(); return; }

  if (!strcmp(line, "PING"))        { Serial.println("PONG"); return; }
  if (!strcmp(line, "HELLO?"))      { Serial.println("HELLO:STREAMDECK:" FW_VERSION); return; }
  if (!strcmp(line, "CALIBRATE"))   { runCalibration(); drawAll(); return; }

  if (!strcmp(line, "CLEARSTATES")) {
    memset(btnState, 0, sizeof(btnState));
    drawGrid();
    return;
  }

  char *f[10];
  int n = splitFields(line, f, 10);

  if (!strcmp(f[0], "ICON") && n >= 4) {
    upHash   = strtoul(f[1], nullptr, 16);
    upRleLen = strtoul(f[3], nullptr, 10);
    upPos    = 0;
    if (strtoul(f[2], nullptr, 10) != ICON_BYTES || upRleLen == 0 || upRleLen > sizeof(upRle)) {
      Serial.printf("ERR:ICON:%08lx:size\n", (unsigned long)upHash);
      upActive = false;
      return;
    }
    upActive = true;
    return;
  }

  if (!strcmp(f[0], "BEGIN") && n >= 2) {
    memset(&staging, 0, sizeof(staging));
    staging.magic = CFG_MAGIC;
    staging.numPages = constrain(atoi(f[1]), 1, MAX_PAGES);
    syncing = true;
    return;
  }

  if (!strcmp(f[0], "PAGE") && n >= 3 && syncing) {
    int p = atoi(f[1]);
    if (p >= 0 && p < staging.numPages) copyStr(staging.page[p].name, f[2], PAGENAME_LEN);
    return;
  }

  if (!strcmp(f[0], "BTN") && syncing) {
    if (n < 10) { Serial.println("ERR:BTN fields"); return; }
    int p = atoi(f[1]), b = atoi(f[2]);
    if (p < 0 || p >= staging.numPages || b < 0 || b >= BTNS_PER_PAGE) {
      Serial.println("ERR:BTN index");
      return;
    }
    ButtonCfg &bt = staging.page[p].btn[b];
    bt.color   = hexTo565(f[3]);
    bt.onColor = hexTo565(f[4]);
    bt.toggle  = atoi(f[5]) ? 1 : 0;
    bt.icon    = strtoul(f[6], nullptr, 16);
    bt.onIcon  = strtoul(f[7], nullptr, 16);
    copyStr(bt.onLabel, f[8], ONLABEL_LEN);
    copyStr(bt.label, f[9], LABEL_LEN);
    return;
  }

  if (!strcmp(f[0], "END")) {
    if (!syncing) return;
    syncing = false;
    DeckCfg old = cfg;
    cfg = staging;
    saveConfigIfChanged(old);
    memset(btnState, 0, sizeof(btnState));
    if (curPage >= cfg.numPages) curPage = 0;
    touchActive = false;
    pruneIconFiles();
    preloadIcons();
    drawAll();
    reportNeededIcons();
    Serial.println("OK:SYNC");
    return;
  }

  if (!strcmp(f[0], "STATE") && n >= 4) {
    int p = atoi(f[1]), b = atoi(f[2]);
    if (p < 0 || p >= MAX_PAGES || b < 0 || b >= BTNS_PER_PAGE) return;
    bool v = atoi(f[3]) != 0;
    if (btnState[p][b] == v) return;
    btnState[p][b] = v;
    bool held = touchActive && hitKind == HIT_BTN && hitIndex == b;
    if (p == curPage && !held) drawButton(b, false);
    return;
  }

  if (!strcmp(f[0], "GOTO") && n >= 2) {
    int p = atoi(f[1]);
    if (p >= 0 && p < cfg.numPages && p != curPage) showPage(p, false);
    return;
  }

  Serial.print("ERR:unknown ");
  Serial.println(f[0]);
}

static void pollSerial() {
  static char buf[256];
  static size_t len = 0;
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\n') {
      if (len && buf[len - 1] == '\r') len--;
      buf[len] = 0;
      if (len) handleLine(buf);
      len = 0;
    } else if (len < sizeof(buf) - 1) {
      buf[len++] = c;
    }
  }
}

// ================================================================= touch
static HitKind hitTest(uint16_t tx, uint16_t ty, uint8_t &idx) {
  int16_t x, y, w, h;
  if (ty >= SCREEN_H - NAV_H) {
    for (uint8_t i = 0; i < cfg.numPages; i++) {
      tabRect(i, x, y, w, h);
      if (tx >= x - GAP / 2 && tx < x + w + GAP / 2) { idx = i; return HIT_TAB; }
    }
    return HIT_NONE;
  }
  for (uint8_t i = 0; i < BTNS_PER_PAGE; i++) {
    btnRect(i, x, y, w, h);
    if (tx >= x && tx < x + w && ty >= y && ty < y + h) {
      if (slotEmpty(cfg.page[curPage].btn[i])) return HIT_NONE;
      idx = i;
      return HIT_BTN;
    }
  }
  return HIT_NONE;
}

static void pollTouch() {
  uint16_t tx, ty;
  bool touched = tft.getTouch(&tx, &ty, TOUCH_THRESHOLD);
  uint32_t now = millis();

  if (touched) {
    lastTouchMs = now;
    if (touchActive || now - releaseMs < DEBOUNCE_MS) return;

    touchActive = true;
    hitKind = hitTest(tx, ty, hitIndex);
    pressStartMs = now;

    if (hitKind == HIT_BTN) {
      Serial.printf("PRESS:%u:%u\n", curPage, hitIndex);   // send first, then draw
      drawButton(hitIndex, true);
    } else if (hitKind == HIT_TAB && hitIndex != curPage) {
      showPage(hitIndex, true);
    }
    return;
  }

  if (touchActive && now - lastTouchMs > RELEASE_MS) {
    if (hitKind == HIT_BTN) {
      uint32_t shown = now - pressStartMs;
      if (shown < MIN_FLASH_MS) delay(MIN_FLASH_MS - shown);
      touchActive = false;
      drawButton(hitIndex, false);
    }
    touchActive = false;
    hitKind = HIT_NONE;
    releaseMs = millis();
  }
}

// ================================================================= main
void setup() {
  Serial.setRxBufferSize(4096);    // layout sync + icon chunks arrive in bursts
  Serial.begin(SERIAL_BAUD);

  tft.init();
  tft.setRotation(1);
  tft.fillScreen(C_BG);

  fsOk = LittleFS.begin(true);     // formats the FS partition on first use
  if (fsOk && !LittleFS.exists("/i")) LittleFS.mkdir("/i");

  bool haveCal = loadCalibration();
  bool wantCal = splashWantsCalibration(haveCal);
  if (!haveCal || wantCal) runCalibration();
  else tft.setTouch(calData);

  memset(btnState, 0, sizeof(btnState));
  loadConfig();
  preloadIcons();
  drawAll();

  Serial.println("BOOT:STREAMDECK:" FW_VERSION);
}

void loop() {
  pollSerial();
  pollTouch();

  static uint32_t lastLinkCheck = 0;
  if (millis() - lastLinkCheck > 500) {
    lastLinkCheck = millis();
    bool linked = everRx && (millis() - lastRxMs < LINK_TIMEOUT_MS);
    if (linked != linkShown) drawStatusDot();
  }
  delay(2);
}
