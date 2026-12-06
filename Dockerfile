# Filmzwilling as a container for a server (see docs/DEPLOYMENT.md).
# Data (MovieLens, SQLite, backups) lives in the /data volume, never in the image.
FROM python:3.12-slim-bookworm AS build
WORKDIR /src
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir --prefix=/install .

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FILMZWILLING_DATA_DIR=/data \
    FORWARDED_ALLOW_IPS=*
RUN useradd --uid 10001 --create-home --home-dir /home/app --shell /usr/sbin/nologin app \
    && mkdir /data && chown app:app /data
COPY --from=build /install /usr/local
USER app
WORKDIR /home/app
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
CMD ["filmzwilling", "serve", "--host", "0.0.0.0", "--port", "8000"]
