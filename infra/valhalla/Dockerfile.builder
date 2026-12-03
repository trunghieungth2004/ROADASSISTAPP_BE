FROM ghcr.io/valhalla/valhalla:latest

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        python3 \
        python3-pip \
    && rm -rf /var/lib/apt/lists/*

RUN pip3 install --no-cache-dir --break-system-packages google-cloud-storage \
    || pip3 install --no-cache-dir google-cloud-storage

WORKDIR /app

COPY build_tiles.py /app/build_tiles.py

ENTRYPOINT ["python3", "/app/build_tiles.py"]
