FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive \
    BOT_CONTAINERIZED=1 \
    BOT_CHANNEL="" \
    BOT_UPLOADS_DIR=/app/backend/uploads

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash \
    ca-certificates \
    curl \
    docker.io \
    ffmpeg \
    fonts-liberation \
    pulseaudio \
    pulseaudio-utils \
    xvfb \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/bot-worker

COPY bot-worker/requirements.txt /app/bot-worker/requirements.txt
RUN pip install --no-cache-dir -r /app/bot-worker/requirements.txt \
    && python -m playwright install chromium --with-deps

COPY bot-worker /app/bot-worker
COPY docker-bots /app/docker-bots
COPY frontend/src/assets/face-lib /app/frontend/src/assets/face-lib
COPY frontend/src/assets/face-models /app/frontend/src/assets/face-models

RUN sed -i 's/\r$//' /app/docker-bots/entrypoint.sh \
    && chmod +x /app/docker-bots/entrypoint.sh \
    && mkdir -p /app/backend/uploads/bot_audio

ENTRYPOINT ["/app/docker-bots/entrypoint.sh"]
