import json

import pytest

from warehouse.publish import publish_graph


class Result:
    def __init__(self, row=None):
        self.row = row

    def consume(self):
        return self

    def single(self, strict=False):
        return self.row


class Session:
    def __init__(self, state):
        self.state = state
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def run(self, statement, **params):
        self.calls.append(statement)
        if 'MERGE (w:WarehouseSnapshot' in statement:
            return Result(self.state)
        return Result()


class Driver:
    def __init__(self, state):
        self.session_instance = Session(state)

    def session(self, database=None):
        return self.session_instance


def metadata(token='t1', version=1, counts=None):
    return dict(snapshot='fixture', token=token, version=version,
                counts=counts or {'movie': 1})


def test_published_snapshot_with_other_token_is_rejected():
    state = dict(token='other', version=1, counts=json.dumps({'movie': 1}), ready=True)
    with pytest.raises(ValueError, match='同名异源快照'):
        publish_graph(Driver(state), None, metadata())


def test_published_snapshot_with_other_counts_is_rejected():
    state = dict(token='t1', version=1, counts=json.dumps({'movie': 2}), ready=False)
    with pytest.raises(ValueError, match='同名异源快照'):
        publish_graph(Driver(state), None, metadata())


def test_published_snapshot_with_other_version_is_rejected():
    state = dict(token='t1', version=2, counts=json.dumps({'movie': 1}), ready=False)
    with pytest.raises(ValueError, match='同名异源快照'):
        publish_graph(Driver(state), None, metadata())


def test_ready_snapshot_is_not_rewritten():
    state = dict(token='t1', version=1, counts=json.dumps({'movie': 1}), ready=True)
    driver = Driver(state)
    publish_graph(driver, None, metadata())
    assert not any('UNWIND' in statement for statement in driver.session_instance.calls)