#!/usr/bin/env bash
# пресеты: грубый робот-баритон (не копия чьего-то голоса)
set -e
declare -A FX=(
 [baritone]="rubberband=pitch=0.89"
 [tin]="aecho=0.8:0.55:3|7:0.35|0.25,highpass=f=160,lowpass=f=6500,equalizer=f=2200:t=q:w=1.2:g=5"
 [gruff]="rubberband=pitch=0.88,aeval='tanh(2.2*val(0))/tanh(2.2)',aecho=0.8:0.5:4|8:0.3|0.2,highpass=f=140,lowpass=f=7000,equalizer=f=2400:t=q:w=1:g=4"
 [gruff-fast]="rubberband=pitch=0.88:tempo=1.08,aeval='tanh(2.2*val(0))/tanh(2.2)',aecho=0.8:0.5:4|8:0.3|0.2,highpass=f=140,lowpass=f=7000,equalizer=f=2400:t=q:w=1:g=4"
 [robot]="aeval='val(0)*(0.6+0.4*sin(2*PI*45*t))',equalizer=f=1800:t=q:w=1:g=4"
)
for sp in aidar eugene; do for name in "${!FX[@]}"; do d="fx-$sp-$name"; mkdir -p "$d"
  for f in v5-$sp/*.wav; do ffmpeg -nostdin -hide_banner -loglevel error -y -i "$f" -af "${FX[$name]},alimiter=limit=0.95" -ar 48000 -ac 1 -c:a pcm_s16le "$d/$(basename "$f")"; done
done; done
