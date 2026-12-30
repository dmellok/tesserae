/* Host integration check. Draw a real scene into LVGL's unquantised buffer,
 * then run the firmware's packer and compare every pixel to the WASM output. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include "tn.h"
#include "native_it8951_ink.h"
#include "panel/drivers/it8951_row.h"

enum { W = 1872, H = 1404 };
_Alignas(64) static uint8_t luma[W * H], packed[W * H / 2], wire[W / 2];
static uint32_t now;
static uint32_t tick(void) { return now; }
static void flush(lv_display_t *d, const lv_area_t *area, uint8_t *pixels)
{
    (void)area;
    (void)pixels;
    lv_display_flush_ready(d);
}

int main(int argc, char **argv)
{
    assert(argc == 3);
    FILE *scene = fopen(argv[1], "rb"), *pixels = fopen(argv[2], "rb");
    assert(scene && pixels);
    static char json[256 * 1024 + 1];
    size_t len = fread(json, 1, sizeof json, scene);
    assert(len && len < sizeof json);
    fclose(scene);
    lv_init();
    lv_tick_set_cb(tick);
    lv_display_t *display = lv_display_create(W, H);
    lv_display_set_color_format(display, LV_COLOR_FORMAT_L8);
    lv_display_set_buffers(display, luma, NULL, sizeof luma, LV_DISPLAY_RENDER_MODE_DIRECT);
    lv_display_set_flush_cb(display, flush);
    tn_host_t host = {0};
    tn_t *tn = tn_create(display, TN_GLASS_INK16, &host);
    char error[128];
    assert(tn && tn_load(tn, json, error, sizeof error));
    for (now = 8; now <= 200; now += 8) lv_timer_handler();

    native_it8951_frame_t frame = {luma, packed, NULL, W, H, 0};
    native_ink_area_t full = {0, 0, W - 1, H - 1};
    assert(native_it8951_pack(&frame, full).has_gray);
    assert(native_it8951_pack(&frame, full).changed.x2 < 0);
    for (int y = 0; y < H; y++) {
        it8951_mirror_row(packed + y * (W / 2), wire, W / 2);
        for (int x = 0; x < W; x++) {
            int physical = W - 1 - x;
            int level = (wire[physical / 2] >> ((physical & 1) ? 0 : 4)) & 15;
            if (y == 20) assert(level == x / 117);
            assert(level == tn_ink_level(luma[y * W + x], 16));
            for (int c = 0; c < 3; ++c) assert(fgetc(pixels) == level * 17);
            assert(fgetc(pixels) == 255);
        }
    }
    assert(fgetc(pixels) == EOF);
    fclose(pixels);
    tn_destroy(tn);
    puts("All 2,628,288 pixels match the mirrored E1003 firmware output.");
}
