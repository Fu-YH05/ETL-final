"""Test hook: ETL_FAIL_AFTER_WRITES=N raises after N writes inside a guarded
connection, so acceptance tests can prove whole-transaction rollback."""
import os


class GuardedConnection:
    def __init__(self, conn, env='ETL_FAIL_AFTER_WRITES'):
        self.conn = conn
        self.limit = int(os.environ.get(env, '0') or 0)
        self.writes = 0

    def execute(self, *args, **kwargs):
        result = self.conn.execute(*args, **kwargs)
        self.writes += 1
        if self.limit and self.writes >= self.limit:
            raise RuntimeError(f'injected failure after {self.writes} writes')
        return result
