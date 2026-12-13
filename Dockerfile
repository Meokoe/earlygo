FROM caddy:2-alpine AS gateway

FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app

COPY --from=gateway /usr/bin/caddy /usr/local/bin/caddy
COPY pyproject.toml .
COPY reverse_trip reverse_trip
COPY api api
RUN pip install --no-cache-dir '.[web]' \
    && useradd --create-home earlygo \
    && install -d -o earlygo -g earlygo /app/.reverse-trip

COPY web web
COPY .streamlit/config.toml .streamlit/config.toml
COPY deploy/Caddyfile deploy/Caddyfile

USER earlygo
EXPOSE 8080
STOPSIGNAL SIGINT
HEALTHCHECK --start-period=75s --interval=30s --timeout=5s CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.getenv('PORT', '8080') + '/health', timeout=3).close()"]
CMD ["python", "-m", "web.serve", "--proxy"]
