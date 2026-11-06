"""Independent empty-database end-to-end acceptance (DAG 3) — manual only.

Runs tests.verify_fresh_acceptance inside the Airflow container: drops/creates the
dedicated acceptance database, migrates from zero, loads the fixed small-sample
fixture (cross-edition merge, ambiguity, same-name persons, pre-order, pre-seeded
wrong merge), runs the full chain, compares against the committed normalized
snapshot, and injects one mid-transaction crash per writing module to prove
rollback.  Never touches the production `etl` database.
"""
from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.bash import BashOperator

from etl_tasks import etl_task, module_env, PROJECT

default_args = {
    'owner': 'etl',
    'start_date': datetime(2026, 11, 5),
    'retries': 1,
    'retry_delay': timedelta(minutes=1),
}

with DAG(
    'amazon_movies_empty_db_acceptance',
    default_args=default_args,
    description='空库小样本端到端验收：空库迁移 → 固定样本 → 全链 → 快照 → 故障注入回滚（专用验收库）',
    schedule=None,
    catchup=False,
    max_active_runs=1,
    tags=['etl', 'acceptance'],
) as dag:

    acceptance = BashOperator(
        task_id='empty_db_acceptance',
        bash_command=(
            f'cd {PROJECT} && python -c "import os,sys;'
            "print('cwd',os.getcwd(),'exe',sys.executable,'tmpdir',os.environ.get('TMPDIR'),'uid',os.getuid())\""
            f' && python -m tests.verify_fresh_acceptance'
        ),
        env=module_env(),
    )
