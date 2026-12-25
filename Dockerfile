FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /opt/mediahub

COPY requirements.txt ./
RUN apt-get update \
    && apt-get install -y --no-install-recommends openjdk-21-jre-headless \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r requirements.txt \
    && groupadd --system --gid 10001 mediahub \
    && useradd --system --uid 10001 --gid mediahub --home-dir /opt/mediahub mediahub \
    && mkdir -p /data \
    && chown -R mediahub:mediahub /opt/mediahub /data

COPY --chown=mediahub:mediahub app ./app

USER mediahub
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
