FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m pip install --no-cache-dir .

ENV SIGNAL_KNN_MODEL_PATH=/app/model.joblib
USER 10001:10001
ENTRYPOINT ["signal-provider"]
