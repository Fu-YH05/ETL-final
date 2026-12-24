"""Incremental product/entity enrichment pipeline (DAG 2).

Database health -> migration check -> import new product evidence -> candidate
generation & movie merge -> person merge -> field selection -> lineage report ->
read-only quality gate -> run summary.

Manually triggered at first (schedule=None); switch to a low-frequency schedule only
after the manual runs have proven stable.  max_active_runs=1 keeps concurrent DAG
runs from interleaving idempotent transactions.
"""
import json

from airflow import DAG
from airflow.operators.bash import BashOperator
from datetime import datetime, timedelta

from etl_tasks import etl_task, module_env, PROJECT

default_args = {
    'owner': 'etl',
    'start_date': datetime(2026, 11, 5),
    'retries': 1,
    'retry_delay': timedelta(minutes=1),
}

with DAG(
    'amazon_movies_enrichment',
    default_args=default_args,
    description='增量：商品证据导入 → 候选生成 → 电影/人物合并 → 字段选择 → 血缘 → 只读质量门',
    schedule=None,
    catchup=False,
    max_active_runs=1,
    tags=['etl', 'enrichment'],
) as dag:

    db_health = BashOperator(
        task_id='db_health',
        bash_command=(
            f'cd {PROJECT} && python -c "from etl.local_db import dsn; import psycopg;'
            "c=psycopg.connect(dsn('etl'),connect_timeout=10);"
            "print('db ok, schema', c.execute('SELECT max(version) FROM schema_version').fetchone()[0])\""
        ),
        env=module_env(),
    )

    migrate_check = etl_task(dag, 'migrate_check', 'migrate')

    import_evidence = etl_task(dag, 'import_evidence', 'incoming_evidence')
    classify_products = etl_task(dag, 'classify_products', 'classify_products')
    generate_candidates = etl_task(dag, 'generate_candidates', 'match_imdb_candidates')

    merge_movies = etl_task(dag, 'merge_movies', 'merge_movies')
    merge_people = etl_task(dag, 'merge_people', 'merge_people')
    select_fields = etl_task(dag, 'select_fields', 'select_fields')
    lineage_report = etl_task(dag, 'lineage_report', 'lineage_report')
    quality_gate = etl_task(dag, 'quality_gate', 'quality_gate', retries=0)

    summary = BashOperator(
        task_id='run_summary',
        bash_command=(
            f'cd {PROJECT} && python -c "'
            "from etl.local_db import dsn; import psycopg, json, os;"
            "rid=os.environ['ETL_ORCHESTRATOR_RUN_ID'];"
            "c=psycopg.connect(dsn('etl'),autocommit=True);"
            "rows=c.execute('SELECT job_name,status,(finished_at-started_at),counters->>\\'implementation_version\\' "
            "FROM etl_run WHERE counters->>\\'orchestrator_run_id\\'=%s ORDER BY started_at',(rid,)).fetchall();"
            "print(json.dumps(dict(orchestrator_run_id=rid,runs=[list(r) for r in rows]),default=str))\""
        ),
        env=module_env(),
    )

    db_health >> migrate_check >> import_evidence >> classify_products >> generate_candidates \
        >> merge_movies >> merge_people >> select_fields \
        >> lineage_report >> quality_gate >> summary
