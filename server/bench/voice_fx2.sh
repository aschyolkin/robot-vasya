#!/usr/bin/env bash
# Лёгкая обработка поверх eugene-low (тон уже понижен SSML): хрипотца и «жестяной корпус».
set -e
cd "${1:?каталог out/lab2}"
declare -A FX=(
 [gruff]="aeval='tanh(1.8*val(0))/tanh(1.8)',aecho=0.8:0.4:4:0.25,highpass=f=110,equalizer=f=2400:t=q:w=1:g=3"
 [tin]="aecho=0.8:0.5:3|7:0.3|0.2,highpass=f=140,lowpass=f=7500,equalizer=f=2200:t=q:w=1.2:g=4"
)
for style in plain drawl risefall; do for name in "${!FX[@]}"; do d="low-$style-$name"; mkdir -p "$d"
  for f in low-$style/*.wav; do ffmpeg -nostdin -hide_banner -loglevel error -y -i "$f" -af "${FX[$name]},alimiter=limit=0.95" -ar 48000 -ac 1 -c:a pcm_s16le "$d/$(basename "$f")"; done
done; done
