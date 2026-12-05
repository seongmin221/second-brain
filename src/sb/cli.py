"""sb 명령의 하위 명령 분기."""
from __future__ import annotations

import sys
from typing import List

USAGE = "사용법: sb <hook|note|roots|install> ...\n"


def main(argv: List[str]) -> int:
    if not argv:
        sys.stderr.write(USAGE)
        return 2
    sys.stderr.write(USAGE)
    return 2
