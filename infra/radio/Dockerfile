FROM python:3.12-slim-bookworm

ARG TARGETARCH
ARG INSTALL_TORCH=1

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models/huggingface \
    TRANSFORMERS_CACHE=/models/huggingface \
    XDG_CACHE_HOME=/models/cache \
    HF_HUB_DISABLE_TELEMETRY=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        ffmpeg \
        libgomp1 \
        libsndfile1 \
        libsqlite3-mod-spatialite \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN if [ "$INSTALL_TORCH" = "1" ]; then \
        if [ "$TARGETARCH" = "amd64" ]; then \
            pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu; \
        else \
            pip install --no-cache-dir "torch>=2.4,<3"; \
        fi; \
    fi
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY app /app/app
COPY data /app/data
COPY scripts /app/scripts
COPY tools /app/tools

RUN useradd --create-home --shell /usr/sbin/nologin radio \
    && mkdir -p /data /models /config \
    && chown -R radio:radio /app /data /models

USER radio

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=3)"

CMD ["python", "-m", "app.main"]
