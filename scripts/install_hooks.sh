#!/usr/bin/env bash
# Install the versioned git hooks from scripts/hooks into this clone's hooks
# directory. Git hooks are not versioned, so run this once per clone.
set -euo pipefail

root="$(git rev-parse --show-toplevel)"
hooks_dir="$(git -C "$root" rev-parse --path-format=absolute --git-path hooks)"
mkdir -p "$hooks_dir"

for src in "$root"/scripts/hooks/*; do
  hook="$(basename "$src")"
  dest="$hooks_dir/$hook"
  if [ -e "$dest" ] && ! cmp -s "$src" "$dest"; then
    cp "$dest" "$dest.bak"
    echo "Existing $hook hook backed up to $dest.bak"
  fi
  install -m 0755 "$src" "$dest"
  echo "Installed $hook -> $dest"
done
