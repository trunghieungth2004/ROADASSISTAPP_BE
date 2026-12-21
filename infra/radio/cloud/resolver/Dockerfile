FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        libsqlite3-mod-spatialite \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY cloud/resolver/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY app/__init__.py /app/app/__init__.py
COPY app/geocode.py /app/app/geocode.py
COPY app/searchtext.py /app/app/searchtext.py
COPY app/geodb.py /app/app/geodb.py
COPY app/resolver.py /app/app/resolver.py
COPY app/validation.py /app/app/validation.py
COPY data/outside_region_lexicon.json /app/data/outside_region_lexicon.json
COPY cloud/resolver/app.py /app/resolver_service.py

USER nobody

CMD ["uvicorn", "resolver_service:app", "--host", "0.0.0.0", "--port", "8080"]
