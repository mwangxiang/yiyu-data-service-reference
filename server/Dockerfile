FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    YIYU_DATABASE_PATH=/data/yiyu.sqlite3

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && addgroup --system yiyu \
    && adduser --system --ingroup yiyu --home /app yiyu \
    && mkdir -p /data \
    && chown -R yiyu:yiyu /data /app

USER yiyu
EXPOSE 8080
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2).read()"]
CMD ["uvicorn", "yiyu_data_service.app:app", "--host", "0.0.0.0", "--port", "8080"]

