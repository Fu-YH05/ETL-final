"""Project-local PostgreSQL runtime; no service install or system configuration."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import zipfile

ROOT=Path(__file__).resolve().parents[1]


def setup():
    runtime=ROOT/'.runtime'
    binary=runtime/'pgsql/bin'
    if not (binary/'postgres.exe').exists():
        with zipfile.ZipFile(runtime/'postgresql.zip') as archive:
            for item in archive.infolist():
                if item.filename.startswith(('pgsql/bin/','pgsql/lib/','pgsql/share/')):
                    resolved=(runtime/item.filename).resolve()
                    if not resolved.is_relative_to(runtime.resolve()):
                        raise ValueError('Archive path escapes runtime')
                    archive.extract(item,runtime)
    local=ROOT/'.local'
    local.mkdir(exist_ok=True)
    settings=local/'database.json'
    if not settings.exists():
        settings.write_text(json.dumps(dict(host='127.0.0.1',port=55432,user='etl',
                                            password=secrets.token_urlsafe(32))),encoding='utf-8')
    config=json.loads(settings.read_text(encoding='utf-8'))
    data=local/'pgdata'
    flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
    if not (data/'PG_VERSION').exists():
        pw=local/'init-password.txt'
        pw.write_text(config['password'],encoding='utf-8')
        try:
            subprocess.run([str(binary/'initdb.exe'),'-D',str(data),'-U',config['user'],
                            '--pwfile',str(pw),'--auth=scram-sha-256','--encoding=UTF8','--locale=C'],
                           check=True,creationflags=flags)
        finally:
            pw.unlink(missing_ok=True)
    import psycopg
    try:
        with psycopg.connect(**config,dbname='postgres',connect_timeout=3):
            ready=True
    except psycopg.OperationalError:
        ready=False
    if not ready:
        listen_addresses=os.environ.get('ETL_LISTEN_ADDRESSES','127.0.0.1')
        subprocess.run([str(binary/'pg_ctl.exe'),'-D',str(data),'-l',str(local/'postgres.log'),
                        '-o',f"-h {listen_addresses} -p {config['port']} -c timezone=UTC",'-w','start'],
                       check=True,creationflags=flags)
    # A fresh project runtime is compact-v3 only.  The legacy schema deliberately
    # remains in sql/schema.sql as rebuild evidence, but is no longer initialized.
    for name in ('etl','etl_compact_acceptance'):
        with psycopg.connect(**config,dbname='postgres',autocommit=True) as conn:
            if not conn.execute('SELECT 1 FROM pg_database WHERE datname=%s',(name,)).fetchone():
                from psycopg import sql
                conn.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        with psycopg.connect(**config,dbname=name,autocommit=True) as conn:
            if conn.execute("SELECT to_regclass('public.schema_version')").fetchone()[0] is None:
                tables=conn.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='public'").fetchone()[0]
                if tables:
                    raise ValueError('Refusing initialization of a non-empty unversioned database')
                conn.execute((ROOT/'sql/compact_schema.sql').read_text(encoding='utf-8'))
        from .migrate import migrate
        migrate(name)
    return config


def dsn(dbname='etl', allow_override=True):
    """Connection info for `dbname`.

    Locally this reads .local/database.json.  Inside Airflow containers the project
    checkout is mounted read-only and the local database does not exist, so set
    ETL_DSN (e.g. postgresql://etl:password@host.docker.internal:55432/etl) and the
    host/port/user/password come from there; the requested dbname still wins.
    allow_override=False is for reconciliation code that must always compare the
    explicitly named databases, even inside an Airflow replay environment.
    """
    import os
    from psycopg.conninfo import make_conninfo
    # Airflow replay isolation: force every module to one database without
    # changing the DAG task arguments.  The production/default value is unset.
    override_database = os.environ.get('ETL_DATABASE_OVERRIDE') if allow_override else None
    if override_database:
        dbname = override_database
    override = os.environ.get('ETL_DSN')
    if override:
        parts = override.rsplit('/', 1)
        base, _ = parts[0], (parts[1] if len(parts) > 1 else '')
        return make_conninfo(base, dbname=dbname)
    config=json.loads((ROOT/'.local/database.json').read_text(encoding='utf-8'))
    return make_conninfo(**config,dbname=dbname)


if __name__=='__main__':
    import psycopg
    config=setup()
    with psycopg.connect(**config,dbname='etl',autocommit=True) as conn:
        schema=conn.execute('SELECT max(version) FROM schema_version').fetchone()[0]
    print(json.dumps(dict(status='ready',schema=schema,host=config['host'],port=config['port'],
                          databases=['etl','etl_compact_acceptance'])))
