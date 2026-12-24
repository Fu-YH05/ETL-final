"""Shared task builders for the ETL DAGs.

Every etl module keeps its own run_id (in its report and etl_run row); the Airflow
orchestration id is threaded through ETL_ORCHESTRATOR_RUN_ID so one DAG run can be
traced across all module reports, and reports of a DAG run land under
data/reports/<database>/<dag_run.run_id>/ (ETL_REPORT_SUBDIR).  No datasets are
passed through XCom — tasks communicate only via the database and these env vars.
"""
import os

from airflow.operators.bash import BashOperator

PROJECT = '/opt/etl'


def module_env(**extra):
    env = {
        # /home/airflow/.local/bin may shadow `python` with a pip stub lacking our
        # dependencies; put the real interpreter first.
        'PATH': '/usr/local/bin:' + os.environ.get('PATH', ''),
        'PYTHONPATH': PROJECT,
        'ETL_DSN': os.environ.get('ETL_DSN', ''),
        'ETL_DATABASE_OVERRIDE': os.environ.get('ETL_DATABASE_OVERRIDE', ''),
        'ETL_ORCHESTRATOR_RUN_ID': '{{ dag_run.run_id }}',
        'ETL_REPORT_SUBDIR': '{{ dag_run.run_id }}',
    }
    env.update(extra)
    return env


def etl_task(dag, task_id, module, args='', extra_env=None, retries=1):
    """BashOperator running `python -m etl.<module>`.  All etl modules are idempotent
    and transactional, so a single retry on failure is safe."""
    return BashOperator(
        task_id=task_id,
        bash_command=f'cd {PROJECT} && python -m etl.{module} {args}',
        env=module_env(**(extra_env or {})),
        dag=dag,
        retries=retries,
    )
