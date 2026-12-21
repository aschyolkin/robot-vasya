#!/usr/bin/env bash
# Скачать только проверенные словари и модели для автономного TTS на CPU.
set -euo pipefail
root=${1:?укажите локальный каталог моделей}
manifest="$(dirname "$0")/ruaccent.sha256"
url=https://huggingface.co/ruaccent/accentuator/resolve/b78ae5ea1e62beaf138bed1865cd8c3b0b5ca855
while read -r digest name; do
    file="$root/$name"
    if [[ -f $file ]] && printf '%s  %s\n' "$digest" "$file" | sha256sum -c --status; then
        continue
    fi
    mkdir -p "$(dirname "$file")"
    tmp=$(mktemp "$file.XXXXXX")
    curl -fsSL --retry 3 -o "$tmp" "$url/${name#ruaccent-v1/}"
    printf '%s  %s\n' "$digest" "$tmp" | sha256sum -c --status
    chmod 0644 "$tmp"
    mv -- "$tmp" "$file"
done < "$manifest"
