"""claude -p 대역. 환경 변수로 응답을 정한다.

- FAKE_CLAUDE_OUT: stdout으로 낼 파일
- FAKE_CLAUDE_EXIT: 종료 코드 (기본 0)
- FAKE_CLAUDE_SLEEP: 응답 전 잠자는 초
- FAKE_CLAUDE_LOG: 받은 argv·stdin·cwd·SB_DISABLE_HOOKS를 JSON으로 적을 파일
"""
import json
import os
import sys
import time


def main() -> int:
    stdin = sys.stdin.read()
    log = os.environ.get("FAKE_CLAUDE_LOG")
    if log:
        with open(log, "w", encoding="utf-8") as f:
            json.dump({"argv": sys.argv[1:], "stdin": stdin, "cwd": os.getcwd(),
                       "env_sb_disable": os.environ.get("SB_DISABLE_HOOKS")}, f, ensure_ascii=False)
    time.sleep(float(os.environ.get("FAKE_CLAUDE_SLEEP", "0")))
    out = os.environ.get("FAKE_CLAUDE_OUT")
    if out:
        with open(out, encoding="utf-8") as f:
            sys.stdout.write(f.read())
    return int(os.environ.get("FAKE_CLAUDE_EXIT", "0"))


if __name__ == "__main__":
    sys.exit(main())
