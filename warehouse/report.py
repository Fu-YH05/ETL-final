"""Render a warehouse workload JSON report as Markdown for the project report."""
import argparse
import json
from pathlib import Path
from statistics import mean, pstdev

MEASURES = {
    'ratings': '读取 movie_stats 预聚合评分',
    'positive_body': '读取 movie_stats 预聚合正文情感',
    'popular_cast': '两人/三人组合均按 profile 切换实时聚合与预聚合',
}


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def timing(entry):
    if 'error' in entry:
        return entry['error']
    samples = entry.get('samples_ms', [])
    if not samples:
        return f"{entry['median_ms']:.3f}"
    return f"{entry['median_ms']:.3f}（{mean(samples):.3f}±{pstdev(samples):.3f}）"


def case_table(case):
    by_key = {(entry['engine'], entry.get('profile')): entry for entry in case['results']}
    engines = list(dict.fromkeys(entry['engine'] for entry in case['results']))
    lines = ['| 引擎 | 基线中位数（均值±标准差，ms） | 优化中位数（均值±标准差，ms） | 加速比 | 返回行数 | 优化结果 |',
             '| --- | ---: | ---: | ---: | ---: | --- |']
    for engine in engines:
        baseline = by_key.get((engine, 'baseline'))
        optimized = by_key.get((engine, 'optimized'))
        baseline_text = timing(baseline) if baseline else '—'
        optimized_text = timing(optimized) if optimized else '—'
        speedup = '—'
        if baseline and optimized and 'median_ms' in baseline and 'median_ms' in optimized and optimized['median_ms']:
            speedup = f"{baseline['median_ms'] / optimized['median_ms']:.2f}×"
        rows = optimized.get('row_count', '—') if optimized and 'row_count' in optimized else '—'
        status = optimized.get('error', '正常') if optimized else '未运行'
        lines.append(f'| {engine} | {baseline_text} | {optimized_text} | {speedup} | {rows} | {status} |')
    return '\n'.join(lines)


def render(report):
    engines = report.get('engines', [])
    scope = '跨引擎结果一致' if len(engines) > 1 else '单引擎基线/优化结果一致'
    lines = [f"# 数据仓库查询实测：{report['snapshot']}", '',
             f"- 运行时间：{report.get('started_at', '')} 至 {report.get('finished_at', '')}",
             f"- 计时轮数：{report['cases'][0]['repeats'] if report['cases'] else '—'}",
             f"- 引擎：{', '.join(engines)}",
             f"- Spark 仓库根目录：{report.get('spark_root', '未记录')}",
             '- 计时口径：预热一次后取各轮完整取回结果的耗时中位数。', '']
    for case in report['cases']:
        lines.extend([f"## {case['id']}（{case['query']}）", '',
                      f"参数：`{json.dumps(case['parameters'], ensure_ascii=False)}`；"
                      f"{scope}：`{case['consistent']}`；完整：`{case['complete']}`。", '',
                      f"优化措施：{MEASURES.get(case['query'], '共用计划（对照）')}。", '',
                      case_table(case), ''])
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description='把 warehouse.workload 的 JSON 结果渲染为 Markdown')
    parser.add_argument('report')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    text = render(load(args.report))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding='utf-8')
        print(args.output)
    else:
        print(text)


if __name__ == '__main__':
    main()