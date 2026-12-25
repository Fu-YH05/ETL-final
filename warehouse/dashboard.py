import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import coverage, lineage
from .benchmark import Benchmark
from .federation.benchmark import run as run_federation
from .federation.catalog import catalog
from .federation.coordinator import StageError
from .queries import FIELDS, QUERIES

STATIC = Path(__file__).with_name('static')
ASSETS = {'/federation': ('index.html', 'text/html'),
          '/': ('index.html', 'text/html'), '/app.css': ('app.css', 'text/css'),
          '/app.js': ('app.js', 'text/javascript'),
          '/favicon.svg': ('favicon.svg', 'image/svg+xml'),
          '/coverage': ('coverage.html', 'text/html'),
          '/coverage.js': ('coverage.js', 'text/javascript'),
          '/lineage': ('lineage.html', 'text/html'),
          '/lineage.js': ('lineage.js', 'text/javascript')}


class Dashboard(HTTPServer):
    def __init__(self, port, runner, host='127.0.0.1'):
        super().__init__((host, port), Handler)
        self.runner = runner


class Handler(BaseHTTPRequestHandler):
    def send_body(self, data, mime, status=200):
        self.send_response(status)
        self.send_header('Content-Type', f'{mime}; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, value, status=200):
        self.send_body(json.dumps(value, ensure_ascii=False).encode('utf-8'), 'application/json', status)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ASSETS:
            file, mime = ASSETS[parsed.path]
            self.send_body((STATIC / file).read_bytes(), mime)
        elif parsed.path == '/api/federation/catalog':
            self.send_json(dict(snapshot=self.server.runner.snapshot, queries=catalog()))
        elif parsed.path == '/api/catalog':
            self.send_json(dict(snapshot=self.server.runner.snapshot, queries=[
                dict(id=key, title=entry.title, note=entry.note, fields=[
                    dict(id=field, label=FIELDS[field][0], min=FIELDS[field][1], max=FIELDS[field][2],
                         default=FIELDS[field][3])
                    for field in entry.fields]) for key, entry in QUERIES.items()]))
        elif parsed.path == '/api/coverage':
            try:
                params = parse_qs(parsed.query)
                refresh = params.get('refresh', ['0'])[0] in ('1', 'true')
                self.send_json(coverage.summary(self.server.runner.database,
                                                self.server.runner.snapshot,
                                                refresh=refresh))
            except Exception as exc:
                self.send_json(dict(error=f'覆盖率数据不可用（{type(exc).__name__}）'), 503)
        elif parsed.path == '/api/lineage':
            params = parse_qs(parsed.query)
            try:
                self.send_json(lineage.search(
                    params.get('kind', [''])[0], params.get('value', [''])[0],
                    self.server.runner.database, self.server.runner.snapshot))
            except ValueError as exc:
                self.send_json(dict(error=str(exc)), 400)
            except Exception as exc:
                self.send_json(dict(error=f'血缘数据不可用（{type(exc).__name__}）'), 503)
        else:
            self.send_error(404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ('/api/run', '/api/federation/run', '/api/plan'):
            self.send_error(404)
            return
        if self.headers.get_content_type() != 'application/json':
            self.send_json(dict(error='请求须为 JSON'), 415)
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 16384:
                raise ValueError('请求长度无效')
            body = json.loads(self.rfile.read(length))
            if (not isinstance(body, dict) or not isinstance(body.get('query'), str)
                    or not isinstance(body.get('parameters'), dict)):
                raise ValueError('查询或参数格式错误')
            args = (body['query'], body['parameters'], body.get('repeats', 3))
            if path == '/api/plan':
                answer = self.server.runner.explain(body['query'], body['parameters'])
            elif path == '/api/federation/run':
                answer = run_federation(self.server.runner, *args, mode=body.get('mode', 'parallel'))
            else:
                answer = self.server.runner.run(*args)
        except StageError as exc:
            self.send_json(dict(error=str(exc)), 503)
            return
        except ValueError as exc:
            self.send_json(dict(error=str(exc)), 400)
            return
        except Exception as exc:
            self.send_json(dict(error=f'主快照不可用，请检查 PostgreSQL 连接及快照名（{type(exc).__name__}）'), 503)
            return
        self.send_json(answer)


def main():
    parser = argparse.ArgumentParser(description='启动本地电影数据仓库查询工作台')
    parser.add_argument('snapshot')
    parser.add_argument('--database', default='etl')
    parser.add_argument('--spark-root', default='data/warehouse-parquet')
    parser.add_argument('--port', type=int, default=8086)
    parser.add_argument('--host', default='127.0.0.1', help='容器内展示时设为 0.0.0.0')
    args = parser.parse_args()
    runner = Benchmark(args.database, args.snapshot, args.spark_root)
    try:
        with Dashboard(args.port, runner, host=args.host) as server:
            print(f'http://127.0.0.1:{server.server_port}', flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        runner.close()


if __name__ == '__main__':
    main()
