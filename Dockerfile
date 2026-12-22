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

CMD ["dawncms", "serve", "--host", "0.0.0.0", "--port", "5020"]
