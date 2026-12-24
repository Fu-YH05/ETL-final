"""Static guards for the Airflow DAG task chains.

Airflow adds every operator created inside a ``with DAG(...)`` block to the
DAG, even when the operator is never connected to the ``>>`` chain.  Such a
task becomes an independent root and can run before the data it consumes is
loaded.  These tests parse the DAG files without importing Airflow.
"""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _task_variables(tree):
    tasks = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call)):
            continue
        call = node.value
        name = node.targets[0].id
        function = call.func.id if isinstance(call.func, ast.Name) else ''
        if function == 'etl_task':
            tasks[name] = ast.literal_eval(call.args[1])
        elif function == 'BashOperator':
            for keyword in call.keywords:
                if keyword.arg == 'task_id':
                    tasks[name] = ast.literal_eval(keyword.value)
                    break
    return tasks


def _flatten_chain(node):
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.RShift):
        return _flatten_chain(node.left) + _flatten_chain(node.right)
    if isinstance(node, ast.Name):
        return [node.id]
    return []


def _parse(path):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    chain = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.BinOp) \
                and isinstance(node.value.op, ast.RShift):
            chain.extend(_flatten_chain(node.value))
    return _task_variables(tree), chain


def _assert_all_tasks_are_chained(path):
    tasks, chain = _parse(path)
    assert tasks, f'no tasks found in {path}'
    missing = set(tasks) - set(chain)
    assert not missing, f'{path.name} has unconnected tasks: {sorted(missing)}'
    assert len(chain) == len(set(chain)), f'{path.name} repeats a task in its chain'
    assert chain[-1] == 'summary', f'{path.name} chain must end with summary'
    return tasks, chain


def test_full_replay_connects_every_task_in_data_order():
    tasks, chain = _assert_all_tasks_are_chained(
        ROOT / 'dags/amazon_movies_full_replay.py')
    assert set(tasks) >= {
        'load_reviews', 'classify_products', 'dedupe_reviews',
        'generate_candidates', 'quality_gate',
    }
    assert chain.index('load_reviews') < chain.index('classify_products')
    assert chain.index('load_reviews') < chain.index('dedupe_reviews')
    assert chain.index('classify_products') < chain.index('generate_candidates')
    assert chain.index('dedupe_reviews') < chain.index('lineage_report')
    assert chain.index('dedupe_reviews') < chain.index('quality_gate')


def test_enrichment_classifies_after_import_before_candidates():
    tasks, chain = _assert_all_tasks_are_chained(
        ROOT / 'dags/amazon_movies_enrichment.py')
    assert 'classify_products' in tasks
    assert chain.index('import_evidence') < chain.index('classify_products')
    assert chain.index('classify_products') < chain.index('generate_candidates')
