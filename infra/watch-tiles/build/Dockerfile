FROM ghcr.io/onthegomap/planetiler:latest AS planetiler

FROM python:3.12-slim-bookworm

ARG MAPLIBRE_VERSION=4.7.1

RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    ca-certificates curl \
  && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir playwright==1.49.1 pillow==11.0.0 google-cloud-storage==2.18.2 \
  && playwright install --with-deps chromium

RUN mkdir -p /app/vendor \
  && curl -fsSL -o /app/vendor/maplibre-gl.js \
    "https://unpkg.com/maplibre-gl@${MAPLIBRE_VERSION}/dist/maplibre-gl.js" \
  && curl -fsSL -o /app/vendor/maplibre-gl.css \
    "https://unpkg.com/maplibre-gl@${MAPLIBRE_VERSION}/dist/maplibre-gl.css"

RUN mkdir -p "/app/fonts/Noto Sans Regular" "/app/fonts/Noto Sans Bold" \
  && for stack in "Noto Sans Regular" "Noto Sans Bold"; do \
       encoded="$(printf '%s' "$stack" | sed 's/ /%20/g')"; \
       for start in $(seq 0 256 12032); do \
         end=$((start + 255)); \
         curl -4 -fsSL --retry 2 -o "/app/fonts/$stack/$start-$end.pbf" \
           "https://tiles.openfreemap.org/fonts/$encoded/$start-$end.pbf" || true; \
       done; \
     done

COPY --from=planetiler /app /opt/planetiler
COPY --from=planetiler /opt/java /opt/java

ENV JAVA_HOME=/opt/java/openjdk \
    PATH=/opt/java/openjdk/bin:${PATH}

RUN sed 's#/app/#/opt/planetiler/#g' /opt/planetiler/jib-classpath-file > /opt/planetiler/classpath

COPY build/build.py /app/build.py
COPY build/render.html /app/render.html
COPY build/style-light.json /app/style-light.json
COPY build/style-dark.json /app/style-dark.json
COPY data/hcmc_boundary.json /app/hcmc_boundary.json

WORKDIR /app
ENTRYPOINT ["python3", "/app/build.py"]
