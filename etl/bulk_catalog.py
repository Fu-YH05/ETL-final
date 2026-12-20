"""Full SNAP classification. Run prepare, credits, resolve, then apply."""

import argparse
import ast
import csv
import gzip
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import psycopg
from psycopg.types.json import Jsonb

from .enrich_catalog import (
    BASICS,
    CATALOG,
    apply_row,
    dsn,
    file_source,
    imdb_candidates,
    local_products,
    norm,
    read_releases,
    title_parts,
    decision,
)

OUT = Path("data/reports/bulk")
OLD = Path("data/external/amazon2014.gz")
SOURCES = {"2014": OLD, "2018": CATALOG}
GROUP = re.compile(
    r"\b(collection|anthology|box(?:ed)? set|multi.feature|double pack|triple feature|quadrilogy|seasons?|episodes?|vol(?:ume)?s?|series|workout|fitness|yoga)\b| / ",
    re.I,
)


def save(name, value):
    path = OUT / (name + ".json")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")
    tmp.replace(path)


def load(name):
    return json.loads((OUT / (name + ".json")).read_text(encoding="utf8"))


def prepare():
    OUT.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(dsn()) as conn:
        products = {r[0]: r[1:4] for r in local_products(conn, 0)}
    rows = defaultdict(dict)
    save("inputs", {v: file_source(path) for v, path in {**SOURCES, "imdb": BASICS}.items()})
    for version, path in SOURCES.items():
        with gzip.open(path) as stream:
            for line, raw in enumerate(stream, 1):
                data = ast.literal_eval(raw.decode()) if version == "2014" else json.loads(raw)
                asin = data["asin"]
                if asin not in products or not data.get("title"):
                    continue
                title, key, years = title_parts(data["title"])
                if not key:
                    continue
                rows[asin][version, title] = dict(
                    title=title,
                    key=key,
                    years=sorted(years),
                    version=version,
                    line_no=line,
                    row_sha256=hashlib.sha256(raw).hexdigest(),
                )
        print(version, len(rows), flush=True)
    save("products", products)
    save("titles", {a: list(r.values()) for a, r in rows.items()})
    keys = {r["key"] for rs in rows.values() for r in rs.values()}
    matches, works = imdb_candidates(BASICS, keys, set(read_releases()))
    save("matches", {k: list(v) for k, v in matches.items()})
    save("works", works)
    print(len(works), flush=True)


def imdb_rows(dataset, ids):
    path = BASICS.with_name(dataset + ".tsv.gz")
    source = file_source(path)
    keys = {k.encode() for k in ids}
    with gzip.open(path) as stream:
        next(stream)
        for line, raw in enumerate(stream, 2):
            if raw.partition(b"\t")[0] in keys:
                yield raw.decode().rstrip("\r\n").split("\t"), (
                    dataset,
                    line,
                    hashlib.sha256(raw).hexdigest(),
                )
    save(dataset, source)


def credits():
    ids = {k for k, w in load("works").items() if w["kind"] == "movie"}
    roles = defaultdict(list)
    people = set()
    for row, src in imdb_rows("title.crew", ids):
        for person in row[1].split(","):
            if person.startswith("nm"):
                roles[row[0]].append((person, "director", None, src))
                people.add(person)
    for row, src in imdb_rows("title.principals", ids):
        if row[3] in ("actor", "actress"):
            roles[row[0]].append((row[2], "starring" if int(row[1]) <= 3 else "cast", int(row[1]), src))
            people.add(row[2])
    save("roles", roles)
    save("names", {r[0]: (r[1], s) for r, s in imdb_rows("name.basics", people)})
    print(len(roles), len(people), flush=True)


def review_sample(ids):
    # Excerpts are used in memory only. Evidence records retain source locators.
    with psycopg.connect(dsn()) as conn, conn.cursor(name="bulk_text") as cur:
        cur.execute(
            """SELECT asin,source_file_id,record_no,left(review_text,2000)
          FROM raw_review WHERE asin=ANY(%s::char(10)[]) AND cardinality(validation_errors)=0""",
            (ids,),
        )
        yield from cur


def choose(row, ids, works, since, hits):
    key = row["key"]
    if GROUP.search(row["title"]) or len(row["years"]) > 1:
        return None
    candidates = [
        i
        for i in ids
        if works[i]["kind"] == "movie"
        and (not since or works[i]["year"] <= since + 1)
        and (not row["years"] or works[i]["year"] in row["years"])
    ]
    supported = [i for i in candidates if len(hits.get(i, {})) >= 2]
    if len(supported) == 1 and not any(hits.get(i) for i in candidates if i != supported[0]):
        return supported[0], "title_two_credit_names", 0.97
    if len(ids) == 1 and candidates:
        i = candidates[0]
        if hits.get(i):
            return i, "unique_title_credit_name", 0.96
        if len(key) >= 10 and len(key.split()) >= 2 and key == norm(works[i]["title"]):
            return i, "unique_long_primary_title", 0.88


def review_hits(rows, matches):
    roles, names = load("roles"), load("names")
    patterns = {}
    for key, ids in matches.items():
        if len(ids) > 50:
            continue
        by_name = defaultdict(list)
        for i in ids:
            for person, *_ in roles.get(i, []):
                if person in names:
                    name = names[person][0].casefold()
                    if " " in name and len(name) >= 8 and name not in key:
                        by_name[name].append((i, person))
        if by_name:
            patterns[key] = by_name
    hits = defaultdict(lambda: defaultdict(dict))
    ids = [a for a, rs in rows.items() if rs[0]["key"] in patterns]
    for asin, src, no, text in review_sample(ids):
        if not text:
            continue
        body = text.casefold()
        for name, people in patterns.get(rows[asin][0]["key"], {}).items():
            if name in body and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", body):
                for i, person in people:
                    hits[asin][i].setdefault(person, [src, no])
    save("hits", hits)


def resolve():
    rows, products, matches, works = map(load, ("titles", "products", "matches", "works"))
    review_hits(rows, matches)
    hits = load("hits")
    releases = read_releases()
    result = []
    with (OUT / "review.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["asin", "reviews", "reason", "titles", "imdb_ids"])
        for asin, (count, since, prior) in sorted(products.items(), key=lambda kv: (-kv[1][0], kv[0])):
            if prior != "pending":
                continue
            rs = rows.get(asin, [])
            ids = sorted({i for r in rs for i in matches.get(r["key"], [])})
            reason = "missing_title" if not rs else "conflicting_titles"
            if len({r["key"] for r in rs}) == 1 and len({y for r in rs for y in r["years"]}) <= 1:
                r = max(rs, key=lambda x: (bool(x["years"]), len(x["title"])))
                pool = {r["key"]: {i: works[i] for i in ids}}
                cls, reason, w = decision(
                    r, pool, works, releases if "harry potter" in r["key"] else {}, since
                )
                score = 0.99
                if cls == "pending":
                    candidate = choose(r, ids, works, since, hits.get(asin, {}))
                    if candidate:
                        i, reason, score = candidate
                        w, cls = works[i], "movie"
                if cls == "non_movie" or score < 0.95:
                    cls = "pending"
                if cls != "pending":
                    result.append(
                        dict(
                            **r,
                            asin=asin,
                            decision=cls,
                            basis=reason,
                            work=w,
                            confidence=score,
                            raw_reviews=count,
                            first_year=since,
                            credit_hits=hits.get(asin, {}).get(w["tconst"], {}) if w else {},
                        )
                    )
                    continue
            writer.writerow([asin, count, reason, json.dumps([r["title"] for r in rs]), " ".join(ids)])
    save("resolved", result)
    print(Counter(i["basis"] for i in result))
    print(
        len({i["work"]["tconst"] for i in result if i["work"]}),
        sum(i["raw_reviews"] for i in result if i["work"]),
    )


def apply():
    sources = {v: file_source(p) for v, p in SOURCES.items()}
    imdb = file_source(BASICS)
    if load("inputs") != {**sources, "imdb": imdb}:
        raise ValueError("Source changed since prepare")
    releases = read_releases()
    items = load("resolved")
    states = Counter()
    blocked = {}
    with psycopg.connect(dsn(), autocommit=True) as conn:
        for start in range(0, len(items), 500):
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(hashtext('amazon-catalog-imdb-v1'))")
                for item in items[start : start + 500]:
                    if item["confidence"] < 0.95 or item["decision"] not in ("movie", "series", "boxset"):
                        raise ValueError("Rebuild resolved before applying")
                    if conn.execute(
                        "SELECT classification FROM product_edition WHERE product_id=%s FOR UPDATE",
                        (item["asin"],),
                    ).fetchone() != ("pending",):
                        states["preserved"] += 1
                        continue
                    status = apply_row(conn, item, sources[item["version"]], imdb, releases)
                    states[status] += 1
                    if status != "applied":
                        blocked[item["asin"]] = status
            print(start, states, flush=True)
    save("states", states)
    save("blocked", blocked)


def publish_people():
    roles, names = load("roles"), load("names")
    sources = {k: load(k) for k in ("title.principals", "title.crew", "name.basics")}
    seen = set()
    with psycopg.connect(dsn()) as conn, conn.cursor() as cur:
        works = conn.execute(
            """SELECT DISTINCT m.movie_id,a.final_value #>> '{}'
            FROM movie m JOIN field_selection a ON a.entity_id=m.movie_id::text
            WHERE m.status='active' AND a.entity_type='movie' AND a.field_name='imdb_tconst'
              AND a.valid_to IS NULL ORDER BY 1"""
        ).fetchall()
        for start in range(0, len(works), 500):
            records, persons, assertions, links = [], [], [], []

            def source(src, **info):
                dataset, line, digest = src
                sid = uuid5(NAMESPACE_URL, f"imdb-line:{dataset}:{line}:{digest}")
                records.append(
                    (
                        sid,
                        "imdb_" + dataset.replace(".", "_"),
                        Jsonb(dict(**sources[dataset], line_no=line, **info)),
                        digest,
                    )
                )
                return sid

            for movie, tconst in works[start : start + 500]:
                for nc, role, order, src in roles.get(tconst, []):
                    if nc not in names:
                        continue
                    name, ns = names[nc]
                    person = uuid5(NAMESPACE_URL, "imdb:" + nc)
                    if nc not in seen:
                        seen.add(nc)
                        sid = source(ns, nconst=nc)
                        persons.append((person, name))
                        assertions.append(
                            (
                                uuid5(NAMESPACE_URL, f"{sid}:person:{person}:imdb_nconst"),
                                str(person),
                                Jsonb(nc),
                                Jsonb(nc),
                                sid,
                            )
                        )
                    links.append(
                        (
                            uuid5(NAMESPACE_URL, f"{movie}:{person}:{role}"),
                            movie,
                            person,
                            role,
                            name,
                            order,
                            source(src, tconst=tconst),
                            "IMDb principal billing order <= 3" if role == "starring" else None,
                        )
                    )
            cur.executemany(
                """INSERT INTO source_record(source_record_id,source_type,locator,raw_hash)
                VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                records,
            )
            cur.executemany(
                """INSERT INTO person(person_id,canonical_name,status)
                VALUES(%s,%s,'active') ON CONFLICT DO NOTHING""",
                persons,
            )
            cur.executemany(
                """INSERT INTO field_assertion(assertion_id,entity_type,entity_id,field_name,
                raw_value,normalized_value,source_record_id,rule_version,confidence,quality_status)
                VALUES(%s,'person',%s,'imdb_nconst',%s,%s,%s,'bulk-v1',1,'observed')
                ON CONFLICT DO NOTHING""",
                assertions,
            )
            cur.executemany(
                """INSERT INTO movie_person(credit_id,movie_id,person_id,role,raw_credit,
                billing_order,source_record_id,starring_basis) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING""",
                links,
            )
        print(len(works), len(seen))


if __name__ == "__main__":
    actions = {
        "prepare": prepare,
        "credits": credits,
        "resolve": resolve,
        "apply": apply,
        "people": publish_people,
    }
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=actions)
    actions[parser.parse_args().action]()
