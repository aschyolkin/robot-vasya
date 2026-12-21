#!/usr/bin/env bash
# Собрать итоговый Compose до обращения к TrueNAS.
set -euo pipefail
provider=${1:?tinyasr, gigaam4 или openramble}
tag=${2:?тег образа}
template="$(dirname "$0")/compose.yaml"
[[ $tag =~ ^[a-zA-Z0-9._-]+$ ]] || exit 2
wake=${VASYA_WAKE_MODE:-off}
eou=${VASYA_EOU_ENABLED:-false}
engine=${VASYA_TTS_ENGINE:-silero}
voice=${VASYA_TTS_GIGAEDGE_VOICE:-voice_2}
accent=${VASYA_TTS_RUACCENT:-false}
vision=${VASYA_VISION_ENABLED:-false}
cloud=${VASYA_VISION_CLOUD:-false}
[[ $vision =~ ^(true|false)$ && $cloud =~ ^(true|false)$ ]] || exit 2
[[ $wake =~ ^(off|shadow|gigaedge|livekit)$ && $eou =~ ^(true|false)$ &&
   $engine =~ ^(silero|gigaedge)$ && $voice =~ ^voice_[12]$ && $accent =~ ^(true|false)$ ]] || {
    echo "Неверные параметры детекторов или TTS" >&2; exit 2;
}
ge=${VASYA_WAKE_GIGAEDGE:-0.5}
lk=${VASYA_WAKE_LIVEKIT:-0.1}
end=${VASYA_EOU_THRESHOLD:-0.95}
for value in "$ge" "$lk" "$end"; do
    [[ $value =~ ^0\.[0-9]*[1-9][0-9]*$ ]] || { echo "Нужен порог от 0 до 1" >&2; exit 2; }
done
profile=silero-v5_6_ru-eugene-24000-low-shifted-plus5
tts_memory=1536m
if [[ $engine == gigaedge ]]; then
    profile=gigaedge-1.0.0-$voice-24000
elif [[ $accent == true ]]; then
    tts_memory=2g
fi
if [[ $accent == true ]]; then profile+=-ruaccent-1.6.0; fi
case "$provider" in
    tinyasr) sed "s/@TAG@/$tag/g" "$template" ;;
    gigaam4|openramble)
        sed -e "s/@TAG@/$tag/g" \
            -e "s/VASYA_ASR_PROVIDER: tinyasr/VASYA_ASR_PROVIDER: $provider/" \
            -e 's|ws://vasya-tinyasr:37613/asr|http://vasya-asr:8002|' \
            -e '/^      VASYA_ASR_PROVIDER:/a\      VASYA_ASR_MODE: recording' \
            -e 's/vasya-tinyasr:/vasya-asr:/g' \
            -e "/^  vasya-asr:$/,/^networks:/ {
                s|^    image: shepni-tinyasr:.*|    image: vasya-$provider:$tag|
                s|^    mem_limit: 1g|    mem_limit: 2g|
            }" "$template"
        ;;
    *) echo "Неизвестный ASR: $provider" >&2; exit 2 ;;
esac | sed -e "s/VASYA_WAKE_MODE:.*/VASYA_WAKE_MODE: \"$wake\"/" \
           -e "s/VASYA_WAKE_GIGAEDGE:.*/VASYA_WAKE_GIGAEDGE: \"$ge\"/" \
           -e "s/VASYA_WAKE_LIVEKIT:.*/VASYA_WAKE_LIVEKIT: \"$lk\"/" \
           -e "s/VASYA_EOU_ENABLED:.*/VASYA_EOU_ENABLED: \"$eou\"/" \
           -e "s/VASYA_EOU_THRESHOLD:.*/VASYA_EOU_THRESHOLD: \"$end\"/" \
           -e "s/VASYA_TTS_PROVIDER:.*/VASYA_TTS_PROVIDER: $engine/" \
           -e "/^  tts:$/,/^  [a-z-]*:$/s/^    mem_limit: 1536m/    mem_limit: $tts_memory/" \
           -e "s/VASYA_TTS_ENGINE:.*/VASYA_TTS_ENGINE: $engine/" \
           -e "s/VASYA_TTS_GIGAEDGE_VOICE:.*/VASYA_TTS_GIGAEDGE_VOICE: $voice/" \
           -e "s/VASYA_TTS_RUACCENT:.*/VASYA_TTS_RUACCENT: \"$accent\"/" \
           -e "s/VASYA_TTS_PROFILE:.*/VASYA_TTS_PROFILE: $profile/" |
if [[ $vision == true ]]; then
    sed -e '/^      VASYA_TIMEZONE:/a\      VASYA_VISION_SOURCE: "10.110.112.56"\n      VASYA_VISION_URL: "wss://10.110.111.2:30767/query/v1/"\n      VASYA_VISION_CLOUD: "'"$cloud"'"' \
        -e '/^      - .*\/models\/vad:/a\      - /mnt/data/apps/vasya/vision/control:/vision-control:ro'
else
    cat
fi
