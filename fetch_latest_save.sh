#!/usr/bin/env zsh
set -euo pipefail

SCRIPT_DIR="${0:A:h}"
PROFILES_DIR="${DOS2_PROFILES_DIR:-$HOME/Documents/Larian Studios/Divinity Original Sin 2 Definitive Edition/PlayerProfiles}"
DEST_DIR="$SCRIPT_DIR/Story"
KEEP_EXISTING=false

if [[ "${1:-}" == "--keep" ]]; then
  KEEP_EXISTING=true
elif [[ -n "${1:-}" ]]; then
  echo "Usage: $0 [--keep]" >&2
  echo "  (default) Replace contents of ./Story with only the latest save folder." >&2
  echo "  --keep    Keep existing saves in ./Story and copy the latest save alongside them." >&2
  exit 1
fi

if [[ ! -d "$PROFILES_DIR" ]]; then
  echo "Error: Profiles directory not found: $PROFILES_DIR" >&2
  exit 1
fi

# Find the most recently modified .lsv file across all profiles' Story saves
saves=("$PROFILES_DIR"/*/Savegames/Story/*/*.lsv(N.om))

if (( ${#saves[@]} == 0 )); then
  echo "Error: No .lsv save files found under $PROFILES_DIR" >&2
  exit 1
fi

latest_lsv="${saves[1]}"
latest_save_dir="${latest_lsv:h}"
save_name="${latest_save_dir:t}"
profile_name="${latest_lsv:h:h:h:h:t}"
mtime="$(stat -f '%Sm' -t '%Y-%m-%d %H:%M:%S' "$latest_lsv")"

mkdir -p "$DEST_DIR"

if [[ "$KEEP_EXISTING" == false ]]; then
  # Remove any previous save folders inside ./Story so only the latest remains
  for entry in "$DEST_DIR"/*(N); do
    if [[ "${entry:t}" != "$save_name" ]]; then
      rm -rf "$entry"
    fi
  done
fi

rsync -a --delete "$latest_save_dir/" "$DEST_DIR/$save_name/"

echo "Synced latest save:"
echo "  Profile : $profile_name"
echo "  Save    : $save_name"
echo "  Updated : $mtime"
echo "  Target  : $DEST_DIR/$save_name"
