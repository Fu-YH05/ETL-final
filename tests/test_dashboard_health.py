"""工作台健康检查的单元测试（不启动真实服务）。"""
import json

from warehouse import dashboard


class FakeRunner:
    snapshot = 'bulk_release_v3'
    database = 'etl'
    started = 0


class FakePostgres:
    def __init__(self, database, snapshot):
        self.metadata = {'version': 2, 'token': 'internal-token'}

    def close(self):
        pass


def test_health_ok_and_no_secrets(monkeypatch):
    monkeypatch.setattr(dashboard, 'Postgres', FakePostgres)
    monkeypatch.setattr(dashboard, 'probe', lambda host, port, timeout=0.8: {'ok': True})
    report = dashboard.health(FakeRunner(), busy=False)
    assert report['status'] == 'ok'
    assert report['busy'] is False
    assert set(report['checks']) == {'postgres', 'hdfs', 'spark_master', 'neo4j'}
    text = json.dumps(report, ensure_ascii=False).lower()
    for word in ('password', 'passwd', 'dsn', 'postgresql://'):
        assert word not in text


def test_health_degraded_when_port_closed(monkeypatch):
    monkeypatch.setattr(dashboard, 'Postgres', FakePostgres)

    def probe(host, port, timeout=0.8):
        return {'ok': port == 9000}

    monkeypatch.setattr(dashboard, 'probe', probe)
    report = dashboard.health(FakeRunner(), busy=True)
    assert report['status'] == 'degraded'
    assert report['busy'] is True
    assert report['checks']['neo4j']['ok'] is False


def test_health_degraded_when_postgres_unavailable(monkeypatch):
    class Broken:
        def __init__(self, database, snapshot):
            raise OSError('connection refused')

    monkeypatch.setattr(dashboard, 'Postgres', Broken)
    monkeypatch.setattr(dashboard, 'probe', lambda host, port, timeout=0.8: {'ok': True})
    report = dashboard.health(FakeRunner(), busy=False)
    assert report['status'] == 'degraded'
    assert report['checks']['postgres'] == {'ok': False, 'error': 'OSError'}