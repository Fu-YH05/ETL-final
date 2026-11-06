#!/usr/bin/env bash
set -euo pipefail

airflow db migrate

if airflow users list --output json | python -c '
import json, os, sys
target = os.environ["AIRFLOW_ADMIN_USER"]
users = json.load(sys.stdin)
raise SystemExit(0 if any(row.get("username") == target for row in users) else 1)
'; then
  echo "Airflow administrator already exists"
else
  airflow users create \
    --username "$AIRFLOW_ADMIN_USER" \
    --password "$AIRFLOW_ADMIN_PASSWORD" \
    --firstname Course \
    --lastname Admin \
    --role Admin \
    --email "$AIRFLOW_ADMIN_EMAIL"
fi
