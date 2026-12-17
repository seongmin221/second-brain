"""sb works members|send-test, 그리고 sb bot doctor의 Works 판 (설계 6.9).

- doctor는 보내는 호출을 하지 않는다(참여자 목록 읽기만). 토큰 값은 찍지 않고 길이만 본다.
- members는 참여자 ID와 표시 이름을 stdout에만 쓴다(설정 채우기용, 로그 없음).
- send-test는 --yes가 있을 때만 시험 글 한 건을 보낸다. 부르기 전에 사용자 승인을 매번 받는다(meat-ball 규칙).
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional

from sb.config import Config

MIN_TOKEN = 400  # PAT는 400–500자. 짧으면 Keychain 입력창(128자)에서 잘렸을 수 있다
FIELDS = ("base", "channel", "user", "sender")


def _now() -> datetime:
    return datetime.now().astimezone()


def keychain_hint(purpose: str) -> str:
    from sb.messenger.works_api import KEYCHAIN_ACCOUNT, works_service
    return (f'! read -rs T && security add-generic-password -U -a {KEYCHAIN_ACCOUNT} -s {works_service(purpose)} '
            f'-w "$T"; unset T — 그다음 sb install을 다시 실행해 봇을 띄운다')


def doctor(cfg: Config, *, token_reader: Optional[Callable] = None, api_factory: Optional[Callable] = None,
           is_loaded: Optional[Callable] = None, sb_home: Optional[Path] = None,
           now: Callable[[], datetime] = _now) -> List[str]:
    from sb import launchd
    from sb.bot import ACCESS_KEY, ACCESS_WINDOW
    from sb.config import SB_HOME
    from sb.messenger import MessengerError
    from sb.messenger.works_api import WorksApi, clear_fault, read_fault, read_token, works_service
    from sb.state import local_get
    token_reader = token_reader or read_token
    api_factory = api_factory or (lambda base, token: WorksApi(base, lambda: token))
    is_loaded = is_loaded or launchd.is_loaded
    sb_home = Path(sb_home) if sb_home is not None else SB_HOME

    def ok(good: bool, text: str) -> str:
        return f"{'OK' if good else 'FAIL'} {text}"

    conf = cfg.messenger if isinstance(cfg.messenger, dict) else {}
    missing = [k for k in FIELDS if not isinstance(conf.get(k), str) or not str(conf.get(k)).strip()]
    lines = [ok(not missing and conf.get("type") == "works",
                "설정: messenger 칸 다섯(type works, base, channel, user, sender)이 있음" if not missing
                else f"설정: messenger에 {', '.join(missing)}가 없음 (sb works members로 ID 확인)")]
    if conf.get("user") and conf.get("user") == conf.get("sender"):
        lines.append(ok(False, "설정: user와 sender가 같음 (보내는 계정은 따로 둔다)"))
    service = works_service(cfg.purpose)
    token = None
    try:
        token = token_reader(service)
        short = len(token) < MIN_TOKEN
        lines.append(ok(not short, f"토큰: Keychain {service} ({len(token)}자)"
                        + (f" — {MIN_TOKEN}자보다 짧아 잘렸을 수 있음. 다시 넣기: {keychain_hint(cfg.purpose)}"
                           if short else "")))
    except MessengerError as e:
        lines.append(ok(False, f"토큰: {e}. 넣기: {keychain_hint(cfg.purpose)}"))
    if token and not missing:
        api = api_factory(str(conf["base"]), token)
        try:
            members = api.members(str(conf["channel"]))
            ids = {str(m.get("userId")) for m in members}
            lines.append(ok(True, f"채널: 참여자 목록을 읽음 ({len(members)}명)"))
            old = read_fault(cfg, sb_home)
            if old and old.get("kind") in ("auth", "scope", "no-token"):  # 토큰을 고쳤다: 세션 시작 경고를 지운다
                clear_fault(cfg, sb_home)
            for who, key in (("받는 사용자", "user"), ("보내는 계정", "sender")):
                lines.append(ok(conf[key] in ids, f"멤버: {who}(messenger.{key})"
                                + (" 있음" if conf[key] in ids else "가 채널 멤버가 아님 (채널에 초대)")))
        except MessengerError as e:
            lines.append(ok(False, f"채널: 참여자 목록을 읽지 못함 ({e})"))
    label = launchd.bot_label(cfg.purpose)
    loaded = is_loaded(label)
    lines.append(ok(loaded, f"LaunchAgent: {label} {'올라가 있음' if loaded else '없음 (sb install을 다시 실행)'}"))
    seen = local_get(cfg, ACCESS_KEY, sb_home)
    try:
        fresh = bool(seen) and (now() - datetime.fromisoformat(seen)).total_seconds() <= ACCESS_WINDOW  # type: ignore[arg-type]
    except (ValueError, TypeError):
        fresh = False
    lines.append(ok(fresh, f"접근: 마지막 드라이브 업로드 확인 {seen or '없음'}"
                    + ("" if fresh else f" ({ACCESS_WINDOW // 3600}시간 안이 아니라 봇이 읽지 않음)")))
    fault = read_fault(cfg, sb_home)
    if fault:
        lines.append(ok(False, f"고장 기록: {fault.get('kind')} (HTTP {fault.get('status')}), "
                        f"{fault.get('first')}부터 {fault.get('last')}까지. 토큰이 끊겼으면 다시 넣기: "
                        f"{keychain_hint(cfg.purpose)}"))
    else:
        lines.append(ok(True, "고장 기록: 없음"))
    return lines


def make_messenger(cfg: Config):
    from sb.messenger.works import WorksMessenger
    return WorksMessenger(cfg)


USAGE = "사용법: sb works members | sb works send-test --yes\n"


def main(args: List[str]) -> int:
    from sb.bot import _config_path
    from sb.config import ConfigError, load_config
    from sb.messenger import MessengerError
    if not args or args[0] not in ("members", "send-test"):
        sys.stderr.write(USAGE)
        return 2
    if args[0] == "send-test" and "--yes" not in args[1:]:
        sys.stderr.write("sb works send-test: 실제로 글을 보냅니다. 보내려면 --yes를 붙이세요\n")
        return 2
    try:
        cfg = load_config(_config_path())
        m = make_messenger(cfg)
        if args[0] == "members":
            for mem in m.api.members(m.channel()):
                sys.stdout.write(f"{mem.get('userId')}\t{mem.get('userName')}\n")
            return 0
        m.send_text(f"second-brain 시험 글 ({cfg.device}, {_now():%m-%d %H:%M})")
        sys.stdout.write("보냄: 시험 글 한 건 (채널에서 멘션 알림이 왔는지 확인하세요)\n")
        return 0
    except (ConfigError, MessengerError) as e:
        sys.stderr.write(f"sb works: {e}\n")
        return 1
