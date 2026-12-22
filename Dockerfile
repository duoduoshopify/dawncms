FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY pyproject.toml README.md alembic.ini ./
COPY dawncms ./dawncms
COPY themes ./themes
COPY plugins ./plugins

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir ".[postgres,redis]"

RUN mkdir -p /app/data/uploads
EXPOSE 5020

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5020/healthz', timeout=3)" || exit 1

CMD ["dawncms", "serve", "--host", "0.0.0.0", "--port", "5020"]
