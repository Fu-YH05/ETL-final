"""Full-corpus replay and recovery verification (DAG 1) — manual only.

Environment/disk check -> migration -> raw file hash verification -> full review
loading (resumable) -> count reconciliation -> complete product list -> full quality
gate -> run summary.

schedule=None and max_active_runs=1: this is a replay/recovery demonstration path,
never a routine job. It does not delete or reset the production database.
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
    'retry_delay': timedelta(minutes=2),
}

with DAG(
    'amazon_movies_full_replay',
    default_args=default_args,
    description='全量复跑与恢复验证：哈希 → 可恢复装载 → 精确对账 → 质量门（不清空生产库）',
    schedule=None,
    catchup=False,
    max_active_runs=1,
    tags=['etl', 'replay', 'recovery'],
) as dag:

    env_check = BashOperator(
        task_id='env_check',
        bash_command=(
            f'cd {PROJECT} && python -c "'
            "import shutil; d=shutil.disk_usage('.');"
            "print('disk free GB:', round(d.free/2**30,1));"
            "assert d.free > 4*2**30, 'less than 4 GB free'\""
        ),
        env=module_env(),
    )

    migrate_check = etl_task(dag, 'migrate_check', 'migrate')

    raw_hash_verify = etl_task(dag, 'raw_hash_verify', 'raw_hash_verify', retries=0)

    # Full review loading: batch-based and resumable via the batch manifest.
    load_reviews = etl_task(
        dag, 'load_reviews', 'load_compact_reviews',
        args='--input data/raw/movies.txt.gz --batch-size 10000 --database etl',
    )

    count_reconciliation = etl_task(dag, 'count_reconciliation', 'corpus_reconciliation', retries=0)

    product_list = etl_task(dag, 'product_list', 'product_list_check')
    classify_products = etl_task(dag, 'classify_products', 'classify_products')
    dedupe_reviews = etl_task(dag, 'dedupe_reviews', 'dedupe_reviews')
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

    env_check >> migrate_check >> raw_hash_verify >> load_reviews >> count_reconciliation \
        >> product_list >> classify_products >> dedupe_reviews >> generate_candidates \
        >> merge_movies >> merge_people >> select_fields >> lineage_report \
        >> quality_gate >> summary
