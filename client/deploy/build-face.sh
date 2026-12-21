#!/bin/sh
# Собирать на самой приставке от имени владельца client/.
set -eu
cd "$(dirname "$0")/.."
out=src/face/_transform-$(uname -m).so
tmp=$(mktemp "$out.XXXXXX")
trap 'rm -f "$tmp"' EXIT
"${CC:-gcc}" -std=c11 -O3 -Wall -Wextra -fopenmp -fPIC -shared native/face.c -o "$tmp"
chmod 755 "$tmp"
mv -f "$tmp" "$out"
