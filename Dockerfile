FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    FINOPS_DATA=/app/data/demo

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install ".[portal,azure,agent]" \
    && useradd --create-home --uid 10001 finops \
    && mkdir -p /app/data && chown -R finops /app/data

USER finops
EXPOSE 8501
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health')"
# If no data is mounted, fresh synthetic demo data is generated at start-up,
# so the image runs with no cloud access.
CMD ["sh", "-c", "[ -f \"$FINOPS_DATA/costs.parquet\" ] || finops generate --out \"$FINOPS_DATA\"; exec finops portal --data \"$FINOPS_DATA\" --address 0.0.0.0 --port 8501"]
