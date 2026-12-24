"""조정 수치 원본을 보존하면서 가정한 값과 비교한다."""
import argparse
import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sys


def number(raw):
    try:
        value = Decimal(raw)
    except (TypeError, InvalidOperation):
        raise ValueError(f"숫자 형식 확인: {raw}") from None
    if not value.is_finite():
        raise ValueError(f"유한한 값이 필요합니다: {raw}")
    return value


def read_data(path):
    data = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, strict=True)
        fields = rows.fieldnames or []
        if not {"id", "value"} <= set(fields) or len(set(fields)) != len(fields):
            raise ValueError("중복 없는 열과 id, value가 필요합니다.")
        for row in rows:
            key = (row["id"] or "").strip()
            if not key or key in data or None in row or None in row.values():
                raise ValueError(f"{path}:{rows.line_num} 열 수 또는 id 확인: {key}")
            data[key] = (number(row["value"]), row.get("unit", "").strip(), row.get("note", ""))
    if not data:
        raise ValueError("수치 행이 없습니다.")
    return data


def compare(data, settings):
    changes = {}
    for item in settings:
        key, sep, raw = item.partition("=")
        if not sep or key not in data or key in changes:
            raise ValueError(f"알 수 없거나 중복된 설정: {item}")
        changes[key] = number(raw)
    for key, (old, unit, note) in data.items():
        new = changes.get(key, old)
        diff = new - old
        relative = f"{diff / abs(old) * 100:+.2f}%" if old else "기준 0"
        delta_unit = "%p" if unit == "%" else unit
        yield f"{key}: {old}{unit} → {new}{unit} (차이 {diff:+}{delta_unit}, 상대 {relative}) {note}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--set", action="append", default=[], metavar="ID=값")
    args = parser.parse_args()
    for line in compare(read_data(args.csv), args.set):
        print(line)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, csv.Error) as exc:
        sys.exit(str(exc))
