FROM python:3.11-slim

LABEL org.opencontainers.image.title="StashMovies Lite"
LABEL org.opencontainers.image.description="Lightweight Stash-inspired full movie organizer for MP4 and full DVD images (ISO, IMG, BIN, MDS) with automatic DVD9/DVD5 detection."

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=9998 \
    CONFIG_DIR=/config \
    MEDIA_DIR=/media

RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg \
      p7zip-full \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY web ./web
COPY scrapers ./scrapers

RUN mkdir -p /config/posters /config/performers /config/scrapers /media

VOLUME ["/config", "/media"]
EXPOSE 9998

CMD ["python", "-m", "app.main"]
