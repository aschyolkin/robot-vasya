# Образы для бенчмарка TTS (server/03): по одному на движок, чтобы замеры памяти не смешивались.
#   docker build --target rhvoice -t vasya-bench:rhvoice .   (также piper, silero)
FROM python:3.12.15-slim-trixie AS base
WORKDIR /bench
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# RHVoice 1.14 из Debian trixie non-free (rhvoice — утилита RHVoice-test, rhvoice-russian — голоса)
FROM base AS rhvoice
RUN sed -i 's/^Components: main$/Components: main non-free/' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends rhvoice rhvoice-russian \
    && rm -rf /var/lib/apt/lists/*
COPY tts_bench.py tts_phrases.txt ./

FROM base AS piper
RUN pip install --no-cache-dir piper-tts==1.8.0
COPY tts_bench.py tts_phrases.txt ./

# torch только CPU (без CUDA — экономия гигабайтов)
FROM base AS silero
RUN pip install --no-cache-dir torch==2.14.1 numpy --index-url https://download.pytorch.org/whl/cpu
COPY tts_bench.py tts_phrases.txt ./
