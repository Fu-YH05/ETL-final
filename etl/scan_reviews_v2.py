"""Full-source reconciliation without materializing a second copy of every review."""
import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import gzip
import hashlib
import json
from pathlib import Path
import re

VERSION = "reviews-v2-product-boundary"
FIELD_ORDER = (
    b"product/productId", b"review/userId", b"review/profileName",
    b"review/helpfulness", b"review/score", b"review/time",
    b"review/summary", b"review/text",
)
FIELD_SET = set(FIELD_ORDER)
PRODUCT_PREFIX = b"product/productId:"
ASIN_RE = re.compile(rb"[A-Z0-9]{10}")


def source_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def records(path):
    """A new product prefix starts a record; blank lines inside a review are retained."""
    current = []
    start = 1
    record_no = 0
    with gzip.open(path, "rb") as stream:
        for line_no, line in enumerate(stream, 1):
            clean = line.rstrip(b"\r\n")
            if clean.startswith(PRODUCT_PREFIX) and current:
                record_no += 1
                yield record_no, start, line_no - 1, current
                current = []
                start = line_no
            elif not current:
                start = line_no
            current.append(clean)
        if current and any(line.strip() for line in current):
            record_no += 1
            yield record_no, start, line_no, current


def fields_from_lines(lines):
    fields = {}
    errors = []
    previous = None
    for line in lines:
        key, separator, value = line.partition(b":")
        if separator and key in FIELD_SET:
            if key in fields:
                errors.append("duplicate_field:" + key.decode("ascii"))
            else:
                fields[key] = value[1:] if value.startswith(b" ") else value
            previous = key
        elif previous in (b"review/text", b"review/summary"):
            fields[previous] += b"\n" + line
        elif line.strip():
            errors.append("unrecognized_line")
    for key in FIELD_ORDER:
        if key not in fields:
            errors.append("missing_field:" + key.decode("ascii"))
    return fields, errors


def decode_value(value):
    try:
        return value.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        # Explicit reversible single-byte fallback. It is marked, never presented as verified text encoding.
        return value.decode("latin-1"), "latin-1-fallback"


def validate(fields, errors):
    asin = fields.get(b"product/productId", b"")
    if not ASIN_RE.fullmatch(asin):
        errors.append("invalid_asin")
    helpful = re.fullmatch(rb"(\d+)/(\d+)", fields.get(b"review/helpfulness", b""))
    if not helpful or int(helpful[1]) > int(helpful[2]):
        errors.append("invalid_helpfulness")
    try:
        score = Decimal(fields.get(b"review/score", b"").decode("ascii"))
        if not score.is_finite() or not 1 <= score <= 5:
            raise ValueError
    except (UnicodeDecodeError, InvalidOperation, ValueError):
        errors.append("invalid_score")
    try:
        timestamp = int(fields.get(b"review/time", b""))
        datetime.fromtimestamp(timestamp, timezone.utc)
    except (ValueError, OverflowError, OSError):
        errors.append("invalid_time")
    return asin


def scan(input_path, output_dir, sample_limit=20):
    source = Path(input_path).resolve()
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    file_hash = source_sha256(source)
    products = set()
    users = set()
    error_records = Counter()
    encoding_records = Counter()
    samples = []
    total = valid = quarantined = 0
    first_time = None
    last_time = None
    for number, line_start, line_end, lines in records(source):
        total += 1
        fields, errors = fields_from_lines(lines)
        asin = validate(fields, errors)
        if ASIN_RE.fullmatch(asin):
            products.add(asin)
        user = fields.get(b"review/userId", b"")
        if user:
            users.add(user)
        fallback_fields = []
        for key, raw in fields.items():
            _, encoding = decode_value(raw)
            if encoding != "utf-8":
                fallback_fields.append(key.decode("ascii"))
        if fallback_fields:
            encoding_records.update(["latin-1-fallback"])
        if errors:
            quarantined += 1
            error_records.update(set(errors))
            if len(samples) < sample_limit:
                samples.append(dict(record_no=number, line_start=line_start, line_end=line_end,
                    errors=sorted(set(errors)), fallback_fields=fallback_fields,
                    raw_sha256=hashlib.sha256(b"\n".join(lines)).hexdigest()))
        else:
            valid += 1
        timestamp = fields.get(b"review/time")
        if timestamp and timestamp.isdigit():
            value = int(timestamp)
            first_time = value if first_time is None else min(first_time, value)
            last_time = value if last_time is None else max(last_time, value)
        if number % 250000 == 0:
            print(json.dumps({"records": number, "products": len(products), "users": len(users)}), flush=True)
    manifest_path = output / "product_manifest.csv.gz"
    with gzip.open(manifest_path, "wt", encoding="utf-8", newline="", compresslevel=6) as stream:
        writer = csv.writer(stream)
        writer.writerow(("asin", "original_url", "status", "status_reason"))
        for asin in sorted(products):
            text = asin.decode("ascii")
            writer.writerow((text, f"https://www.amazon.com/dp/{text}", "pending", "not_attempted"))
    report = dict(
        parser_version=VERSION, source_path=str(source), source_sha256=file_hash,
        source_size_bytes=source.stat().st_size,
        completed_at=datetime.now(timezone.utc).isoformat(),
        read_records=total, valid_records=valid, quarantined_records=quarantined,
        distinct_products=len(products), distinct_nonempty_users=len(users),
        error_record_counts=dict(error_records), encoding_record_counts=dict(encoding_records),
        earliest_review_time_unix=first_time, latest_review_time_unix=last_time,
        official_reference=dict(reviews=7911684, products=253059, users=889176),
        differences_from_reference=dict(reviews=total-7911684, products=len(products)-253059, users=len(users)-889176),
        product_manifest=str(manifest_path), exception_samples=samples,
        rules=dict(record_boundary="new product/productId prefix", text_blank_lines="preserved",
            decoding="UTF-8; explicit reversible Latin-1 fallback marked for review"),
    )
    if total != valid + quarantined:
        raise AssertionError("read_records must equal valid + quarantined")
    temporary = output / "full_reconciliation.json.tmp"
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(output / "full_reconciliation.json")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    scan(args.input, args.output)
