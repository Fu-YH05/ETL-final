import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from time import perf_counter
from typing import Callable


@dataclass(frozen=True)
class Step:
    name: str
    engine: str
    action: Callable
    needs: tuple[str, ...] = ()


class StageError(RuntimeError):
    pass


def execute(plan, backends, params, parallel, measure_payload=False):
    outputs = {}
    trace = []
    pending = list(plan)
    start = perf_counter()

    def invoke(step, inputs):
        begin = perf_counter()
        try:
            rows = step.action(backends.get(step.engine), params, *inputs)
        except Exception as exc:
            reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            raise StageError(f'{step.engine} · {step.name} 失败（{reason}）') from exc
        end = perf_counter()
        return rows, dict(stage=step.name, engine=step.engine, needs=step.needs,
                          input_rows=sum(map(len, inputs)), output_rows=len(rows),
                          start_ms=(begin-start)*1000, elapsed_ms=(end-begin)*1000)

    with ThreadPoolExecutor(max_workers=3) as pool:
        while pending:
            ready = {}
            for step in pending:
                if all(key in outputs for key in step.needs):
                    # Never share a database session between simultaneous jobs.
                    ready.setdefault(step.engine, step)
                    if not parallel:
                        break
            if not ready:
                raise ValueError('查询计划存在循环或缺失依赖')
            jobs = {}
            for step in ready.values():
                inputs = [outputs[key] for key in step.needs]
                jobs[step] = pool.submit(invoke, step, inputs) if len(ready) > 1 else invoke(step, inputs)
            for step, job in jobs.items():
                outputs[step.name], metric = job.result() if len(ready) > 1 else job
                metric['parallel_group'] = len(ready) > 1
                trace.append(metric)
                pending.remove(step)
    elapsed = (perf_counter()-start)*1000
    if measure_payload:
        # Estimated logical result sizes, excluding protocol and compression overhead.
        for item in trace[:-1]:
            rows = outputs[item['stage']]
            item['payload_bytes'] = 2 + sum(len(json.dumps(row, ensure_ascii=False,
                separators=(',', ':')).encode('utf8')) for row in rows) + max(0, len(rows)-1)
    return outputs[plan[-1].name], elapsed, trace
