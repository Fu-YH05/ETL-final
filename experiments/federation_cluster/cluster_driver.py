"""Cluster-mode Python driver used for v3-cluster-5x.

It is launched inside a Spark worker by RunPython.java.  A generated,
untracked cluster_runtime_config module supplies ETL_DSN, NEO4J_URI and
NEO4J_PASSWORD; environment variables are accepted as a fallback.
"""
import json, os, time, traceback
from contextlib import closing
from urllib.request import Request, urlopen

try:
    import cluster_runtime_config as cfg
except ImportError:
    cfg = None


def setting(name, env_name, default=None):
    if cfg is not None and hasattr(cfg, name):
        return getattr(cfg, name)
    return os.environ.get(env_name, default)


def post_result(payload):
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    candidates = setting('RESULT_URLS', 'FEDERATION_RESULT_URLS', 'http://host.docker.internal:8765/result')
    if isinstance(candidates, str):
        candidates = [candidates]
    last = None
    for url in candidates:
        try:
            request = Request(url, data=data, headers={'Content-Type': 'application/json'}, method='POST')
            with urlopen(request, timeout=30) as response:
                print('posted', url, response.status, flush=True)
                return True
        except Exception as exc:
            last = f'{url}: {type(exc).__name__}: {exc}'
    print('POST_FAILED', last, flush=True)
    return False


def expected_group_count(query):
    return 8 if query == 'popular_cast' else 2


def experiment_accepted(results, workload):
    """Six cases, all accepted, and all 24 result groups must be present."""
    if len(results) != len(workload):
        return False
    for case, result in zip(workload, results):
        if result.get('id') != case['id'] or result.get('accepted') is not True:
            return False
        if len(result.get('results', [])) != expected_group_count(case['query']):
            return False
    return True


def exit_code(payload, saved):
    """Return zero only when the experiment passed and its result was persisted."""
    return 0 if payload.get('ok') is True and saved else 1


def main():
    os.environ['ETL_DSN'] = setting('ETL_DSN', 'ETL_DSN', '')
    os.environ['WAREHOUSE_NEO4J_URI'] = setting('NEO4J_URI', 'WAREHOUSE_NEO4J_URI', 'bolt://neo4j:7687')
    os.environ['WAREHOUSE_NEO4J_PASSWORD'] = setting('NEO4J_PASSWORD', 'WAREHOUSE_NEO4J_PASSWORD', '')
    from pyspark.sql import SparkSession
    from warehouse.benchmark import Benchmark
    from warehouse.federation.benchmark import run
    spark = (SparkSession.builder
             .master(setting('MASTER', 'FEDERATION_MASTER', 'spark://spark-master:7077'))
             .appName('FederationV3Cluster5-Python')
             .config('spark.cores.max', setting('CORES_MAX', 'FEDERATION_CORES_MAX', '3'))
             .config('spark.executor.memory', '1g')
             .config('spark.sql.session.timeZone', 'UTC')
             .config('spark.ui.enabled', 'false').getOrCreate())
    spark.sparkContext.setLogLevel('ERROR')
    workload = [
        {'id': 'adventure-pairs', 'query': 'popular_cast', 'parameters': {'genre': 'Adventure', 'size': 2}},
        {'id': 'adventure-triples', 'query': 'popular_cast', 'parameters': {'genre': 'Adventure', 'size': 3, 'start': 2000, 'end': 2010}},
        {'id': 'two-hop', 'query': 'actor_network', 'parameters': {'actor': 'Tom Hanks', 'depth': 2}},
        {'id': 'similar-films', 'query': 'recommendation', 'parameters': {'seed': 'Letters From a Killer'}},
        {'id': 'annual-trend', 'query': 'director_trend', 'parameters': {'director': 'Steven Spielberg'}},
        {'id': 'quality-pairs', 'query': 'quality_network', 'parameters': {'threshold': 1000, 'minimum': 40}},
    ]
    results = []
    try:
        with closing(Benchmark('etl', 'bulk_release_v3', 'hdfs://namenode:9000/warehouse')) as runner:
            runner.spark = spark
            for case in workload:
                started = time.time()
                result = run(runner, case['query'], case['parameters'], 5, 'compare')
                results.append(dict(id=case['id'], **result))
                print('CASE', case['id'], result['accepted'], result['complete'], result['consistent'], result['nonempty'], round(time.time()-started, 2), flush=True)
        ok = experiment_accepted(results, workload)
        payload = dict(ok=ok, results=results, completed_at=time.time())
        if not ok:
            payload['error'] = 'six cases were not all accepted with 24 result groups'
    except Exception:
        payload = dict(ok=False, error=traceback.format_exc(), results=results, completed_at=time.time())
    try:
        saved = post_result(payload)
    except Exception:
        print('POST_FAILED', traceback.format_exc(), flush=True)
        saved = False
    if payload.get('ok') is not True:
        print('EXPERIMENT_NOT_ACCEPTED', flush=True)
    if not saved:
        print('RESULT_NOT_SAVED', flush=True)
    return exit_code(payload, saved) == 0


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
