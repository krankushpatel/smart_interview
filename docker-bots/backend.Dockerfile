FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    ffmpeg \
    nodejs \
    npm \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/backend

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend/vendor/zoom-sdk/package.json /app/backend/vendor/zoom-sdk/package.json
RUN npm --prefix /app/backend/vendor/zoom-sdk install --no-audit --no-fund --legacy-peer-deps

COPY backend /app/backend
COPY frontend/src/assets/face-lib /app/frontend/src/assets/face-lib
COPY frontend/src/assets/face-models /app/frontend/src/assets/face-models

RUN mkdir -p /app/backend/uploads

EXPOSE 7500

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "7500"]
