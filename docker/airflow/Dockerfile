# Airflow image for the ETL course project.  Extends the official image with the
# only third-party runtime dependency of the etl package (psycopg 3).
FROM apache/airflow:2.10.5-python3.12
USER airflow
RUN pip install --no-cache-dir "psycopg[binary]==3.3.7"
