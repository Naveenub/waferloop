# Runs the audit-ship CronJobs (infra/k3s/audit.yaml): python -m audit_ship ship|anchor|verify.
# Only the two modules it needs are copied. UID 10001 must match the audit writers (the log file
# is created 0600), see docs/phase-5-checklist.md.
FROM python:3.12.7-slim
RUN pip install --no-cache-dir "boto3==1.35.36" "psycopg[binary]==3.2.3"
COPY data/audit_log.py data/audit_ship.py /app/
ENV PYTHONPATH=/app PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
ENTRYPOINT ["python", "-m", "audit_ship"]
