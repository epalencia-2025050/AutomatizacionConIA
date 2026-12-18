FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright HOME=/tmp
WORKDIR /app
COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir -r requirements.txt && python -m playwright install --with-deps chromium && rm -rf /var/lib/apt/lists/*
RUN groupadd -g 10001 fel && useradd -M -u 10001 -g fel fel && install -d -o fel -g fel -m 700 /data
COPY src/ ./src/
COPY config/selectors.yaml ./config/selectors.yaml
COPY deploy/sat.yaml ./config/settings.yaml
USER 10001:10001
CMD ["python","-m","src.agent.server"]
