# Runs the audit-ship CronJobs (infra/k3s/audit.yaml): python -m audit_ship ship|anchor|verify.
# Only the two modules it needs are copied. UID 10001 must match the audit writers (the log file
# is created 0600), see docs/phase-5-checklist.md.
# Pinned patch tag plus apt upgrade so the Trivy gate sees current OS fixes; bump the tag for Python fixes. pip is removed after install.
FROM python:3.12.16-slim
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir "boto3==1.35.36" "psycopg[binary]==3.2.3" \
    && pip uninstall -y pip
COPY data/audit_log.py data/audit_ship.py /app/
ENV PYTHONPATH=/app PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
ENTRYPOINT ["python", "-m", "audit_ship"]
