#!/usr/bin/env bash
# Build a distributable archive of the tracked files at HEAD.
#
# Usage: scripts/build_tarball.sh [-o OUTPUT] [-n NAME]
#   -o OUTPUT  output path (default: <repo root>/<NAME>.tar.gz)
#   -n NAME    top-level directory / base name (default: repository directory name)
#
# Only files tracked by git are archived (git archive), so untracked and
# gitignored files such as .env or local data can never end up in the archive.
# Development-only paths are left out; see EXCLUDES below.
set -euo pipefail

EXCLUDES=(
  ':(exclude).github'
  ':(exclude).gitignore'
  ':(exclude)AGENTS.md'
  ':(exclude)mock_test.py'
  ':(exclude)requirements-dev.txt'
  ':(exclude)tests'
)

output=""
name=""
while getopts "o:n:h" opt; do
  case "$opt" in
    o) output="$OPTARG" ;;
    n) name="$OPTARG" ;;
    *) sed -n '2,10p' "$0"; exit 2 ;;
  esac
done

root="$(git rev-parse --show-toplevel)"
cd "$root"

name="${name:-$(basename "$root")}"
output="${output:-$root/$name.tar.gz}"
commit="$(git rev-parse --short HEAD)"

tmp="$(mktemp "${output}.XXXXXX")"
trap 'rm -f "$tmp"' EXIT

git archive --format=tar --prefix="$name/" HEAD -- . "${EXCLUDES[@]}" | gzip -n -9 > "$tmp"
chmod 0644 "$tmp"
mv -f "$tmp" "$output"
trap - EXIT

bytes="$(wc -c < "$output" | tr -d ' ')"
size="$(awk -v b="$bytes" 'BEGIN { printf (b >= 1048576) ? "%.1f MiB" : "%.1f KiB", (b >= 1048576) ? b/1048576 : b/1024 }')"
echo "Built $output ($size / $bytes bytes, $(tar tzf "$output" | wc -l | tr -d ' ') entries) from commit $commit"
