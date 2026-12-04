#pragma once
// Types live in a header so the Arduino IDE's auto-generated prototypes can see them.
#include <stdint.h>

#define GRID_COLS       4
#define GRID_ROWS       2
#define BTNS_PER_PAGE   (GRID_COLS * GRID_ROWS)
#define MAX_PAGES       6
#define LABEL_LEN       32
#define ONLABEL_LEN     16
#define PAGENAME_LEN    10

// Icons: 48x48, per pixel RGB565 (little-endian) + 8-bit alpha
#define ICON_W          48
#define ICON_H          48
#define ICON_PX         (ICON_W * ICON_H)
#define ICON_BYTES      (ICON_PX * 3)
#define ICON_RLE_MAX    (ICON_BYTES + ICON_PX / 128 + 16)

struct ButtonCfg {
  char     label[LABEL_LEN];
  char     onLabel[ONLABEL_LEN];
  uint16_t color;
  uint16_t onColor;
  uint8_t  toggle;
  uint32_t icon;        // CRC32 of the icon data, 0 = no icon
  uint32_t onIcon;      // icon while toggled ON, 0 = same as icon
};

struct PageCfg {
  char      name[PAGENAME_LEN];
  ButtonCfg btn[BTNS_PER_PAGE];
};

struct DeckCfg {
  uint32_t magic;
  uint8_t  numPages;
  PageCfg  page[MAX_PAGES];
};

struct IconSlot {
  uint32_t hash;        // 0 = slot free
  uint8_t *data;        // ICON_BYTES, allocated on first use
  uint32_t lastUse;
};

enum HitKind : uint8_t { HIT_NONE, HIT_BTN, HIT_TAB };

constexpr uint16_t rgb(uint8_t r, uint8_t g, uint8_t b) {
  return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3);
}
