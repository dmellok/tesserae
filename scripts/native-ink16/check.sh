#!/bin/sh
# Run from the server repository with paths to the renderer and firmware.
set -eu
native=${1:?renderer checkout}
fw=${2:?firmware checkout}
test_dir=$(mktemp -d)
trap 'rm -f "$test_dir/frame.rgba" "$test_dir/compare" "$test_dir/pack"; rmdir "$test_dir"' EXIT
scene=examples/native/gray16-diagnostic.json
node scripts/native-ink16/check.mjs "$scene" "$test_dir/frame.rgba"
cc -std=c11 -Wall -Wextra -Werror -I "$fw/src" "$fw/test/test_native_it8951_ink.c" \
    "$fw/src/native_it8951_ink.c" -o "$test_dir/pack"
"$test_dir/pack"
cc -std=c11 -DLV_CONF_INCLUDE_SIMPLE -I "$native/core" -I "$native/third_party/lvgl" -I "$fw/src" \
    scripts/native-ink16/check_frame.c "$fw/src/native_it8951_ink.c" \
    "$native/build/libtn.a" "$native/build/liblvgl.a" -lm -o "$test_dir/compare"
"$test_dir/compare" "$scene" "$test_dir/frame.rgba"
