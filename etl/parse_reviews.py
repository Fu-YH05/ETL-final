"""Streaming parser; committed batch directories are the recovery boundary."""
import argparse
import base64
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil

VERSION = "reviews-v1"
FIELDS = ("product/productId", "review/userId", "review/profileName",
          "review/helpfulness", "review/score", "review/time", "review/summary", "review/text")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def records(path):
    """Blank lines delimit records; locators count decompressed lines, from one."""
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rb") as stream:
        buf, start, number = [], 1, 0
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                if buf:
                    number += 1
                    yield number, start, line_no - 1, b"".join(buf)
                    buf = []
            else:
                if not buf:
                    start = line_no
                buf.append(line)
        if buf:
            yield number + 1, start, line_no, b"".join(buf)


def parse_record(file_hash, number, start, end, raw):
    item = dict(source_review_id=f"src:{file_hash}:{number}", record_no=number,
                line_start=start, line_end=end, raw_sha256=hashlib.sha256(raw).hexdigest(),
                raw_base64=base64.b64encode(raw).decode("ascii"), fields={}, errors=[])
    errors, fields = item["errors"], item["fields"]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        errors.append("invalid_utf8")
        text = raw.decode("utf-8", errors="replace")
    previous = None
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep and key in FIELDS:
            if key in fields:
                errors.append(f"duplicate_field:{key}")
            else:
                fields[key] = value[1:] if value.startswith(" ") else value
            previous = key
        elif previous in ("review/text", "review/summary"):
            fields[previous] += "\n" + line
        else:
            errors.append("unrecognized_line")
    for key in FIELDS:
        if key not in fields:
            errors.append(f"missing_field:{key}")
    asin = fields.get("product/productId", "")
    if not re.fullmatch(r"[A-Z0-9]{10}", asin):
        errors.append("invalid_asin")
    normalized = dict(asin=asin, reviewer_id=fields.get("review/userId") or None,
                      profile_name=fields.get("review/profileName"),
                      summary=fields.get("review/summary"), review_text=fields.get("review/text"))
    try:
        score = Decimal(fields.get("review/score", ""))
        if not score.is_finite() or not 1 <= score <= 5:
            raise ValueError()
        normalized["score"] = str(score)
    except (InvalidOperation, ValueError):
        errors.append("invalid_score")
    helpful = re.fullmatch(r"(\d+)/(\d+)", fields.get("review/helpfulness", ""))
    if helpful and int(helpful[1]) <= int(helpful[2]):
        yes, total = map(int, helpful.groups())
        if total > 9223372036854775807:
            errors.append("helpfulness_overflow")
        else:
            normalized.update(helpful_votes=yes, total_votes=total,
                              helpfulness_ratio=str(Decimal(yes) / Decimal(total)) if total else None)
    else:
        errors.append("invalid_helpfulness")
    try:
        seconds = int(fields.get("review/time", ""))
        normalized.update(review_time_unix=seconds,
                          review_time_utc=datetime.fromtimestamp(seconds, timezone.utc).isoformat())
    except (ValueError, OverflowError, OSError):
        errors.append("invalid_time")
    item["normalized"] = normalized
    item["status"] = "quarantined" if errors else "valid"
    return item


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run(input_path, output, batch_size=10000, max_batches=None, source_url=None, compress=False):
    if batch_size < 1 or (max_batches is not None and max_batches < 1):
        raise ValueError("batch_size and max_batches must be positive")
    source, out = Path(input_path).resolve(), Path(output).resolve()
    out.mkdir(parents=True, exist_ok=True)
    # Exclusive writer; a forcibly killed process may leave this lock. See README.
    lock = out / ".writer.lock"
    handle = lock.open("x", encoding="utf-8")
    try:
        with handle:
            return _run(source, out, batch_size, max_batches, source_url, compress)
    finally:
        lock.unlink(missing_ok=True)


def _run(source, out, batch_size, max_batches, source_url, compress):
    file_hash = sha256(source)
    manifest_path = out / "source.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (manifest["sha256"], manifest["parser_version"], manifest["batch_size"]) != (file_hash, VERSION, batch_size):
            raise ValueError("Input, parser version or batch size changed; use a new output directory")
        if manifest.get('compressed',False) != compress:
            raise ValueError('Compression changed; use a new output directory')
    else:
        manifest = dict(sha256=file_hash, size_bytes=source.stat().st_size,
                        input_path=str(source), source_url=source_url,
                        observed_at=datetime.now(timezone.utc).isoformat(),
                        downloaded_at=None, parser_version=VERSION, batch_size=batch_size,
                        note="Download time must come from acquisition evidence; observed_at is not download time")
        manifest['compressed'] = compress
        evidence = Path(str(source)+'.download.json')
        if evidence.exists():
            download = json.loads(evidence.read_text(encoding='utf-8'))
            if download['sha256'] != file_hash:
                raise ValueError('Acquisition evidence hash differs')
            manifest.update(source_url=download['url'],downloaded_at=download['downloaded_at'])
        tmp = out / "source.json.tmp"
        write_json(tmp, manifest)
        tmp.replace(manifest_path)
    completed, valid, quarantined = 0, 0, 0
    batches = sorted(out.glob("batch-[0-9]*"))
    for index, directory in enumerate(batches, 1):
        meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
        if directory.name != f"batch-{index:08d}" or meta["first_record"] != completed + 1:
            raise ValueError("Non-contiguous committed batches")
        for name, digest in meta["files"].items():
            if sha256(directory / name) != digest:
                raise ValueError(f"Corrupted batch: {directory / name}")
        completed = meta["last_record"]
        valid += meta["valid"]
        quarantined += meta["quarantined"]
    summary_path=out/'summary.json'
    if summary_path.exists():
        prior=json.loads(summary_path.read_text(encoding='utf-8'))
        if (prior.get('complete') is True and prior.get('source_sha256')==file_hash
            and prior.get('parser_version')==VERSION and prior.get('read_records')==completed
            and prior.get('valid_records')==valid and prior.get('quarantined_records')==quarantined):
            return prior
    pending, committed = [], 0
    stopped = False
    for number, start, end, raw in records(source):
        if number <= completed:
            continue
        pending.append(parse_record(file_hash, number, start, end, raw))
        if len(pending) == batch_size:
            v, q = commit_batch(out, len(batches) + committed + 1, pending, compress)
            valid += v
            quarantined += q
            completed = pending[-1]["record_no"]
            pending = []
            committed += 1
            if max_batches and committed >= max_batches:
                stopped = True
                break
    if pending:
        v, q = commit_batch(out, len(batches) + committed + 1, pending, compress)
        valid += v
        quarantined += q
        completed = pending[-1]["record_no"]
    summary = dict(source_sha256=file_hash, parser_version=VERSION, read_records=completed,
                   valid_records=valid, quarantined_records=quarantined,
                   complete=not stopped)
    write_json(out / "summary.json.tmp", summary)
    (out / "summary.json.tmp").replace(out / "summary.json")
    return summary


def commit_batch(out, number, items, compress=False):
    if shutil.disk_usage(out).free < 8*1024**3:
        raise OSError('Less than 8 GiB free; stop safely before committing another batch')
    temp = out / ".pending-batch"
    if temp.exists():
        shutil.rmtree(temp)  # Fixed internal child of the selected output directory.
    temp.mkdir()
    counts = {"valid": 0, "quarantined": 0}
    names = []
    for status, name in (("valid", "valid.jsonl"), ("quarantined", "quarantine.jsonl")):
        name += '.gz' if compress else ''
        names.append(name)
        opener = gzip.open if compress else open
        kwargs = dict(encoding='utf-8',newline='\n')
        if compress:
            kwargs['compresslevel'] = 1
        with opener(temp / name, 'wt', **kwargs) as stream:
            for item in items:
                if item["status"] == status:
                    stream.write(json.dumps(item, ensure_ascii=False) + "\n")
                    counts[status] += 1
    write_json(temp / "meta.json", dict(first_record=items[0]["record_no"],
               last_record=items[-1]["record_no"], **counts,
               files={name: sha256(temp / name) for name in names}))
    temp.rename(out / f"batch-{number:08d}")
    if number%10==0:
        print(json.dumps(dict(batch=number,last_record=items[-1]['record_no'])),flush=True)
    return counts["valid"], counts["quarantined"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--batch-size", type=int, default=10000)
    parser.add_argument("--max-batches", type=int, help="Stop after committed batches for recovery checks")
    parser.add_argument("--source-url")
    parser.add_argument('--compress',action='store_true',help='Gzip JSONL batches to reduce full-data disk usage')
    args = parser.parse_args()
    print(json.dumps(run(args.input, args.output, args.batch_size, args.max_batches, args.source_url,args.compress)))
