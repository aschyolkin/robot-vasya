# Образ сервера «Васи» (ТЗ server/08). Собирается на TrueNAS из ~/robot (контекст — корень проекта):
#   docker build -f server/deploy/Dockerfile -t vasya-server:<версия> .
# Модели ASR/TTS сюда не входят: TTS — отдельный образ (Dockerfile.tts), ASR — этап server/02.
FROM python:3.12.15-slim-trixie

# libopus0 — Opus через ctypes (protocol/opus.py); больше системных пакетов не нужно
RUN apt-get update \
    && apt-get install -y --no-install-recommends libopus0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY server/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-compile -r /tmp/requirements.txt && rm /tmp/requirements.txt
RUN pip install --no-cache-dir --no-compile ai-edge-litert==2.5.0 onnxruntime==1.32.0

COPY protocol/ /app/protocol/
COPY server/ /app/server/
# корень только для чтения (read_only в compose): байткод собираем заранее
RUN python -m compileall -q /app /usr/local/lib/python3.12/site-packages

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 3000:3000
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3)"]
CMD ["python", "-m", "server.api.main", "--host", "0.0.0.0", "--port", "8000"]
