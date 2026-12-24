"""설치된 스킬의 행동 사례를 점검하고 재현용 요청을 출력한다."""
import argparse
import json
from pathlib import Path
import sys


def validate(rows, source):
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{source}: 비어 있지 않은 사례 배열이 필요합니다.")
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or any(
            not isinstance(row.get(key), str) or not row[key].strip()
            for key in ("request", "expected", "avoid")
        ):
            raise ValueError(f"{source} #{index}: request, expected, avoid를 확인하세요.")
    return rows


def collect(root, name):
    core = json.loads((root / "skill-test/core.json").read_text(encoding="utf-8-sig"))
    if not isinstance(core, dict):
        raise ValueError("core.json의 최상위는 스킬별 객체여야 합니다.")
    skills = {p.parent.name: p.parent for p in sorted(root.glob("*/SKILL.md"))}
    if not skills or (name and name not in skills):
        raise ValueError(f"스킬을 찾지 못했습니다: {name or root}")
    for key, folder in skills.items():
        if name and key != name:
            continue
        rows = list(validate(core[key], key)) if key in core else []
        path = folder / "cases.json"
        if path.is_file():
            rows.extend(validate(json.loads(path.read_text(encoding="utf-8-sig")), path))
        if len({r["request"].strip() for r in rows}) != len(rows):
            raise ValueError(f"{key}: 중복 요청을 구분하세요.")
        if name and not rows:
            raise ValueError(f"{name}: 사례 미작성")
        yield key, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("skill", nargs="?")
    selection.add_argument("--studio", action="store_true", help="프로젝트 협업 사례 검사")
    parser.add_argument("--requests-only", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    if args.studio:
        path = root.parents[1] / ".codex/agents/studio-cases.json"
        rows = validate(json.loads(path.read_text(encoding="utf-8-sig")), path)
        if len({row["request"].strip() for row in rows}) != len(rows):
            raise ValueError(f"{path}: 중복 요청을 구분하세요.")
        groups = [("studio", rows)]
    else:
        groups = collect(root, args.skill)
    for key, rows in groups:
        print(key, f"{len(rows)}건" if rows else "미작성")
        if args.skill or args.studio or args.requests_only:
            for i, row in enumerate(rows, 1):
                print(f'{i}. {row["request"]}')
                if not args.requests_only:
                    print("기대:", row["expected"], "주의:", row["avoid"])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
