FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOST=0.0.0.0 \
    PORT=8080 \
    SHOW_BROWSER=false

ARG VALIDATOR_VERSION=8.0.1

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        default-jre-headless \
        curl \
        ca-certificates && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN useradd --create-home --shell /bin/bash appuser && \
    curl -fsSL -o "/app/gtfs-validator-${VALIDATOR_VERSION}-cli.jar" \
        "https://github.com/MobilityData/gtfs-validator/releases/download/v${VALIDATOR_VERSION}/gtfs-validator-${VALIDATOR_VERSION}-cli.jar" && \
    chown -R appuser:appuser /app

COPY --chown=appuser:appuser main.py ./
COPY --chown=appuser:appuser gtfs_app/ ./gtfs_app/
COPY --chown=appuser:appuser LA_Metro_System.geojson ./
COPY --chown=appuser:appuser assets/ ./assets/

USER appuser

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=4)"

CMD ["python", "main.py"]
