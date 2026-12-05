#!/usr/bin/env python3
"""Task 1 확인용: hook 입력을 $SB_PROBE_DIR/<event>-<ns>.json 에 떠 둔다. 출력 없이 exit 0."""
import json
import os
import sys
import time


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else "unknown"
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except ValueError:
        data = {"_raw": raw}
    out_dir = os.environ.get("SB_PROBE_DIR")
    if out_dir:
        record = {
            "event": event,
            "probe_ts_ns": time.time_ns(),
            "stdin": data,
            "env_session_id": os.environ.get("CLAUDE_CODE_SESSION_ID"),
        }
        path = os.path.join(out_dir, "%s-%d.json" % (event, time.time_ns()))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
