"""멈춤 신호 (D91). launchd가 job을 내리거나 지울 때 보내는 SIGTERM과, sb-launcher가 넘기는 HUP·INT를 받는다.

처리기는 예외를 던지지 않는다. 아무 지점에서나 끊으면 lock을 잡거나 갱신하거나 푸는 도중에 끊겨, 클라우드 lock이
TTL까지 남거나 풀린 뒤 되살아난다. 그래서 다음 두 가지만 한다.
- 표시를 남긴다. 루틴은 단계 사이와 claude 호출 뒤에 그 표시를 보고, lock을 정상 경로로 풀고 끝낸다.
- 돌고 있는 claude 그룹을 죽인다. 오래 걸리는 것은 claude뿐이다.
신호가 여러 번 와도 같은 일을 다시 할 뿐이다.
"""
from __future__ import annotations

import signal

SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
_requested = False


def requested() -> bool:
    return _requested


def request(signum: object = None, frame: object = None) -> None:
    global _requested
    _requested = True
    from sb import llm
    llm.kill_running()


def install() -> None:
    """main 스레드에서 부른다."""
    for s in SIGNALS:
        signal.signal(s, request)


def reset() -> None:
    """테스트용."""
    global _requested
    _requested = False
