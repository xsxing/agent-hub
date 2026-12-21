#!/usr/bin/env python3
"""按测试函数数量把 tests/test_*.py 确定性均分到 N 个 CI 分片。

用法：python3 scripts/ci_shards.py <shard_index> <total_shards>
输出：空格分隔的测试文件路径，供 pytest 直接使用。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_TEST_DEF_RE = re.compile(r"^\s*(?:async\s+)?def\s+test_", re.MULTILINE)


def _weight(path: Path) -> int:
    text = path.read_text(encoding="utf-8", errors="ignore")
    return max(1, len(_TEST_DEF_RE.findall(text)))


def shard_files(shard_index: int, total_shards: int) -> list[str]:
    if total_shards < 1 or not 0 <= shard_index < total_shards:
        raise ValueError("shard_index 必须在 [0, total_shards) 范围内")
    files = sorted(Path("tests").rglob("test_*.py"))
    weighted = sorted(
        ((_weight(path), str(path)) for path in files),
        key=lambda item: (-item[0], item[1]),
    )
    shards: list[list[str]] = [[] for _ in range(total_shards)]
    loads = [0] * total_shards
    for weight, path in weighted:
        target = min(range(total_shards), key=lambda i: (loads[i], len(shards[i]), i))
        shards[target].append(path)
        loads[target] += weight
    return sorted(shards[shard_index])


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: ci_shards.py <shard_index> <total_shards>", file=sys.stderr)
        return 2
    try:
        files = shard_files(int(sys.argv[1]), int(sys.argv[2]))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(" ".join(files))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
