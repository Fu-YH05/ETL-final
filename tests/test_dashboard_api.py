import http.client
import json
import threading

from warehouse.dashboard import Dashboard


class FailingRunner:
    snapshot = 'fixture'

    def run(self, query, parameters, repeats):
        raise RuntimeError('database down')

    def close(self):
        pass


def post(port, payload):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    body = json.dumps(payload)
    connection.request('POST', '/api/run', body=body,
                       headers={'Content-Type': 'application/json'})
    response = connection.getresponse()
    data = json.loads(response.read())
    connection.close()
    return response.status, data


def test_count_check_reuses_runner_and_refreshes_only_requested_snapshot():
    class Runner:
        snapshot = 'fixture'
        verified = {'spark': 'old'}

        def run(self, query, parameters, repeats):
            assert not self.verified
            self.verified.update(dict.fromkeys(('postgres', 'spark', 'neo4j'), 'current'))
            return dict(complete=True, token='current')

    runner = Runner()
    server = Dashboard(0, runner)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        body = dict(query='release_year', parameters=dict(year=2001), repeats=1, verify_counts=True)
        assert post(server.server_port, dict(body, snapshot='other'))[0] == 400
        assert runner.verified == {'spark': 'old'}
        status, answer = post(server.server_port, dict(body, snapshot='fixture'))
        assert status == 200 and answer['counts_verified']
    finally:
        server.shutdown()
        server.server_close()


def test_dashboard_reports_unavailable_database():
    server = Dashboard(0, FailingRunner(), host='127.0.0.1')
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, data = post(server.server_port,
                            dict(query='release_year', parameters=dict(year=2001), repeats=1))
        assert status == 503
        assert '主快照不可用' in data['error']
        assert 'RuntimeError' in data['error']
    finally:
        server.shutdown()
        server.server_close()