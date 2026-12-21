FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        libbz2-1.0 \
        libexpat1 \
        libsqlite3-mod-spatialite \
        zlib1g \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY scripts/requirements-gazetteer.txt /tmp/requirements-gazetteer.txt
COPY cloud/gazetteer/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir \
        -r /tmp/requirements-gazetteer.txt \
        -r /tmp/requirements.txt

COPY app/__init__.py /app/app/__init__.py
COPY app/geocode.py /app/app/geocode.py
COPY app/searchtext.py /app/app/searchtext.py
COPY app/geodb.py /app/app/geodb.py
COPY app/resolver.py /app/app/resolver.py
COPY app/validation.py /app/app/validation.py
COPY scripts/build_spatialite.py /app/scripts/build_spatialite.py
COPY scripts/validate_spatialite.py /app/scripts/validate_spatialite.py
COPY data/hcmc_boundary.json /app/data/hcmc_boundary.json
COPY data/hcmc_admin_areas.json /app/data/hcmc_admin_areas.json
COPY data/gazetteer_overrides.json /app/data/gazetteer_overrides.json
COPY data/outside_region_lexicon.json /app/data/outside_region_lexicon.json
COPY cloud/gazetteer/refresh.py /app/refresh.py

ENTRYPOINT ["python3", "/app/refresh.py"]
