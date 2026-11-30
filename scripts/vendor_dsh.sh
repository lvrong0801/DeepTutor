#!/usr/bin/env bash
# Restore built lib/ artifacts + dsh's own prebuilt vendor/cordis into DeepTutor/vendor/deepseek-harness
# Run this after the initial tar-pipe copy (which excludes all lib/ dirs to save size)
set -euo pipefail

SRC="${1:-/d/A-lvrong/PythonProject/deepseek-harness}"
DST="${2:-/d/A-lvrong/PythonProject/DeepTutor/vendor/deepseek-harness}"

if [ ! -d "$SRC/apps" ]; then
  echo "[ERROR] SRC $SRC not a dsh repo" >&2
  exit 1
fi

echo "[INFO] SRC=$SRC"
echo "[INFO] DST=$DST"

# 1. apps/*/lib — CLI entry (bin.js) and desktop-host
for app_dir in "$SRC"/apps/*/; do
  name=$(basename "$app_dir")
  lib_src="$app_dir/lib"
  if [ -d "$lib_src" ]; then
    mkdir -p "$DST/apps/$name"
    rm -rf "$DST/apps/$name/lib"
    cp -r "$lib_src" "$DST/apps/$name/lib"
    echo "[COPY] apps/$name/lib"
  fi
done

# 2. dsh's own prebuilt vendor/cordis
if [ -d "$SRC/vendor/cordis" ]; then
  mkdir -p "$DST/vendor"
  rm -rf "$DST/vendor/cordis"
  cp -r "$SRC/vendor/cordis" "$DST/vendor/cordis"
  echo "[COPY] vendor/cordis"
fi

# 3. packages/*/lib and packages/*/*/lib — all built libs
find "$SRC/packages" -maxdepth 3 -type d -name lib 2>/dev/null | while read -r lib_src; do
  rel="${lib_src#$SRC/}"
  dst_dir="$DST/$rel"
  mkdir -p "$(dirname "$dst_dir")"
  rm -rf "$dst_dir"
  cp -r "$lib_src" "$dst_dir"
done
echo "[COPY] packages/**/lib — done"

# 4. node_modules extraction for CLI runtime only:
#    dsh cli runtime resolves plugins via cordis loader which expects
#    @deepseek-ai/* packages discoverable. We avoid the full 2GB install by
#    symlinking packages into node_modules (works because pnpm workspace is structured).
mkdir -p "$DST/node_modules/@deepseek-ai"
# remove symlinked dir on re-run
rm -rf "$DST/node_modules/@deepseek-ai/cordis"
# dsh's vendor/cordis is special (it's the kernel), link it as @deepseek-ai/cordis
ln -s ../../vendor/cordis "$DST/node_modules/@deepseek-ai/cordis" 2>/dev/null || cp -r "$SRC/vendor/cordis" "$DST/node_modules/@deepseek-ai/cordis"

# Link every package into node_modules so cordis loader can find them
for pkg_json in "$SRC"/packages/*/package.json "$SRC"/packages/*/*/package.json "$SRC"/apps/*/package.json; do
  if [ -f "$pkg_json" ]; then
    pkg_name=$(grep -E '"name"\s*:' "$pkg_json" | head -1 | sed -E 's/.*"name"\s*:\s*"([^"]+)".*/\1/')
    pkg_dir=$(dirname "$pkg_json")
    if [ -n "$pkg_name" ]; then
      dst_link="$DST/node_modules/$pkg_name"
      mkdir -p "$(dirname "$dst_link")"
      rm -rf "$dst_link"
      # relative path from node_modules/<...> back to package dir
      link_target=$(realpath --relative-to="$(dirname "$dst_link")" "$pkg_dir")
      ln -s "$link_target" "$dst_link" 2>/dev/null || cp -r "$pkg_dir" "$dst_link"
    fi
  fi
done

echo "[DONE] vendor size:"
du -sh "$DST" 2>&1 | tail -1
echo "---"
echo "[SMOKE] check bin.js entry:"
ls -la "$DST/apps/cli/lib/bin.js" 2>&1
