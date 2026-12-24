"""기획 문서의 인라인 상대 링크를 역방향으로 추적한다."""
import argparse
from collections import defaultdict, deque
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit


def links(path):
    fence = None
    for line_no, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        marker = re.match(r"^\s*(```+|~~~+)", line)
        if marker:
            tag = marker[1]
            if not fence:
                fence = tag
            elif tag.startswith(fence):
                fence = None
            continue
        if fence:
            continue
        line = re.sub(r"`[^`]*`", "", line)
        for match in re.finditer(r"\]\(\s*(<[^>]+>|[^\s)]+)", line):
            url = urlsplit(match[1].strip("<>"))
            if url.scheme or url.netloc or not url.path or url.path.startswith("/"):
                continue
            yield (path.parent / unquote(url.path)).resolve(), unquote(url.fragment), line_no


def trace(root, target, anchor, max_depth=2):
    reverse = defaultdict(list)
    for source in sorted(root.rglob("*.md")):
        for dest, fragment, line in links(source):
            reverse[dest].append((source, fragment, line))
    queue = deque([(target, 1)])
    visited = {target}
    while queue:
        dest, depth = queue.popleft()
        for source, fragment, line in reverse[dest]:
            if depth == 1 and anchor and fragment != anchor:
                continue
            yield depth, source, line, dest
            if depth < max_depth and source not in visited:
                visited.add(source)
                queue.append((source, depth + 1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="파일 또는 파일#id")
    parser.add_argument("--root", type=Path, default=Path("docs/design"))
    parser.add_argument("--depth", type=int, default=2, help="링크 추적 단계 수 (기본 2)")
    args = parser.parse_args()
    if args.depth < 1:
        parser.error("단계 수는 1 이상이어야 합니다.")
    root = args.root.resolve()
    name, _, anchor = args.target.partition("#")
    target = Path(name).resolve()
    if not root.is_dir() or not name or root not in target.parents:
        parser.error("검색 폴더와 그 안의 대상 경로를 확인하세요.")
    if not target.is_file():
        print("대상 파일 없음. 이전 경로의 참조만 검색합니다.", file=sys.stderr)
    count = 0
    for depth, src, line, dest in trace(root, target, anchor, args.depth):
        print(f"{depth}단계 {src.relative_to(root)}:{line} -> {dest.relative_to(root)}")
        count += 1
    print(f"링크 {count}건. 실제 의존 여부와 링크 없는 참조는 별도 확인하세요.")


if __name__ == "__main__":
    main()
