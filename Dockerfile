# Use an official Python 3.12 runtime matching project requirements (>=3.11)
FROM python:3.12-slim

# Install system dependencies (FFmpeg, Opus/Sodium for Discord VC audio, Node.js for yt-dlp EJS)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    ffmpeg \
    libffi-dev \
    libnacl-dev \
    libopus0 \
    libsodium23 \
    nodejs \
    python3-dev \
    && rm -rf /var/lib/apt/lists/*

# Set the working directory in the container
WORKDIR /app

# Copy the requirements file into the container
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Copy the rest of the application code
COPY . .

# Expose default web dashboard port (Render injects $PORT dynamically at runtime)
EXPOSE 8000

# Default to unified bot + web mode so Render/Docker web health checks bind 0.0.0.0:$PORT
ENV PORT=8000
ENV HOST=0.0.0.0
ENV RUN_MODE=all
ENV PYTHONUNBUFFERED=1

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\", \"8000\")}/health', timeout=4)" || exit 1

# Command to run the application
CMD ["python", "main.py"]
