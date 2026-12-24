import logging
from contextlib import ExitStack, closing
from statistics import median
from time import perf_counter

from ..backends import Postgres
from ..benchmark import ENGINES, PROFILES
from .catalog import QUERIES, parameters
from .coordinator import StageError, execute
from .reference import reference


LOG = logging.getLogger(__name__)


def is_accepted(complete, consistent, nonempty, mode):
    """Official acceptance requires complete, non-empty results and compare agreement."""
    return bool(complete and nonempty and
                (consistent is True if mode == 'compare' else consistent is None))


def measure(engine, profile, run, repeats):
    try:
        rows, _, warm = run(True)
        samples = []
        traces = []
        for _ in range(repeats):
            current, elapsed, trace = run(False)
            if current != rows:
                raise ValueError('重复执行结果或顺序不一致')
            samples.append(elapsed)
            traces.append(trace)
        stages = []
        for i, item in enumerate(warm):
            stages.append(dict(item, elapsed_ms=median(t[i]['elapsed_ms'] for t in traces),
                               start_ms=median(t[i]['start_ms'] for t in traces)))
        return dict(engine=engine, profile=profile, rows=rows, row_count=len(rows),
                    median_ms=median(samples), samples_ms=samples, stages=stages)
    except Exception as exc:
        LOG.exception('Failed to benchmark %s/%s', engine, profile)
        reason = str(exc) if isinstance(exc, (StageError, ValueError)) else type(exc).__name__
        return dict(engine=engine, profile=profile, error=reason)


def run(runner, query, supplied, repeats=3, mode='parallel'):
    p = parameters(query, supplied)
    if type(repeats) is not int or not 1 <= repeats <= 15:
        raise ValueError('计时轮数须为 1 至 15 之间的整数')
    if mode not in ('serial', 'parallel', 'compare'):
        raise ValueError('请选择串行、并行或全部对比')
    plan = QUERIES[query][2]
    results = []
    with ExitStack() as stack:
        pg = stack.enter_context(closing(Postgres(runner.database, runner.snapshot)))
        backends = {}
        for engine in ENGINES:
            try:
                backends[engine] = runner.verified_backend(stack, pg, engine)
            except Exception as exc:
                LOG.exception('Failed to verify %s', engine)
                raise StageError(f'{engine} 连接或快照校验失败（{type(exc).__name__}）') from exc

        if mode == 'compare' and query == 'popular_cast':
            for engine in ENGINES:
                for profile in PROFILES:
                    def single(_, engine=engine, profile=profile):
                        begin = perf_counter()
                        rows = reference(backends[engine], engine, profile, p)
                        return rows, (perf_counter()-begin)*1000, []
                    results.append(measure(engine, profile, single, repeats))

        for strategy in (('serial', 'parallel') if mode == 'compare' else (mode,)):
            def federated(warm, parallel=strategy == 'parallel'):
                return execute(plan, backends, p, parallel, warm)
            results.append(measure('federated', strategy, federated, repeats))

    valid = [r for r in results if 'rows' in r]
    consistent = all(r['rows'] == valid[0]['rows'] for r in valid) if len(valid) > 1 else None
    complete = len(valid) == len(results)
    nonempty = bool(valid) and all(r.get('row_count', 0) > 0 for r in valid)
    accepted = is_accepted(complete, consistent, nonempty, mode)
    if complete and consistent:
        controls = [r['median_ms'] for r in valid if r['engine'] != 'federated']
        serial, parallel = valid[-2:]
        if parallel['median_ms'] and any(s['parallel_group'] for s in parallel['stages']):
            parallel['serial_speedup'] = serial['median_ms'] / parallel['median_ms']
        if controls:
            for r in (serial, parallel):
                if r['median_ms']:
                    r['speedup'] = min(controls) / r['median_ms']
    return dict(snapshot=runner.snapshot, token=pg.metadata['token'], query=query, parameters=p,
                repeats=repeats, consistent=consistent, complete=complete, nonempty=nonempty,
                accepted=accepted, results=results)
