#!/bin/sh
# Собирать на самой приставке от имени владельца client/.
set -eu
cd "$(dirname "$0")/.."
out=src/_camera
tmp=$(mktemp "$out.XXXXXX")
trap 'rm -f "$tmp"' EXIT
"${CC:-gcc}" -std=c11 -O2 -Wall -Wextra native/camera.c -o "$tmp"
chmod 755 "$tmp"
mv -f "$tmp" "$out"
