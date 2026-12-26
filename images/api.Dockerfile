# The API gateway (apps/api) and the static web UI it serves. Used by infra/k3s/api.yaml.
# Left out: KLayout and Surfer (layout and waveform routes stay off) and the SOP embedder (/sop/ask answers 503).
FROM node:22.22.0-slim AS web
WORKDIR /web
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY apps/web/ ./
RUN npm run build

FROM python:3.12.16-slim
COPY images/api-requirements.txt /tmp/requirements.txt
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && pip uninstall -y pip
WORKDIR /app
COPY adapters/ adapters/
COPY agents/ agents/
COPY apps/api/ apps/api/
COPY data/ data/
COPY docs/ docs/
COPY eval/ eval/
COPY services/ services/
COPY tools/ tools/
COPY --from=web /web/out apps/web/out
ENV PYTHONPATH=/app:/app/data:/app/services/fab-analytics:/app/services/design \
    PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["python", "-m", "uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
