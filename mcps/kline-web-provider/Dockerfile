FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src/kline_web_provider_mcp/*.py ./src/kline_web_provider_mcp/
RUN python -m pip install --no-cache-dir .

USER 10001:10001
ENTRYPOINT ["kline-web-provider-mcp"]
