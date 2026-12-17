from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from datetime import datetime, timedelta, timezone
from types import ModuleType

import pytest

import sb

from sb import routine
from sb.config import Config
from sb.drive import Access
from sb.llm import LlmError, LlmResult
from sb.messenger import MessengerError, NullMessenger, Question, save_question
from sb.messenger.file import FileMessenger
from sb.notes import Applied, NoteStore
from sb.routine import StepResult, check_conflicts, find_conflicts, run
from sb.state import LastRun, local_get, local_set, read_last_run, write_json, write_last_run

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=KST)
TODAY = "2026-12-07"


class Env:
    def __init__(self, tmp_path):
        self.brain = tmp_path / "brain"
        for d in ("base", "important", "projects", "inbox", "state", "reports", "archive"):
            (self.brain / d).mkdir(parents=True)
        (self.brain / "important" / "index.md").write_text("# 장기기억\n")
        self.cfg = Config("personal", "mac-mini-seongmin", self.brain, None)
        self.home = tmp_path / "sbh"
        self.out = tmp_path / "out"
        self.messenger = FileMessenger(self.out)
        self.access_result = Access("ok", "업로드됨")
        self.ping_error = None
        self.ticks = 0

    def access(self, cfg, now, sb_home, record=True):
        return self.access_result

    def ping(self, brain_root, log=None):
        if self.ping_error:
            raise self.ping_error
        return LlmResult({"first_line": "# 장기기억"}, {}, 0.0, 3, 1)

    def clock(self):
        self.ticks += 1
        return NOW + timedelta(minutes=self.ticks)

    def run(self, steps=(), **kw):
        kw.setdefault("messenger", self.messenger)
        return run(self.cfg, kw.pop("now", NOW), steps=steps, access=self.access, ping=self.ping,
                   sb_home=self.home, sleep=lambda _: None, clock=self.clock, **kw)

    def messages(self):
        p = self.out / "messages.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def lock_exists(self):
        return (self.brain / "state" / "lock").exists()

    def log_text(self):
        p = self.home / "logs" / f"routine-{TODAY}.log"
        return p.read_text() if p.exists() else ""


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def _lr(date=TODAY, status="ok", ver="0.2.0", device="macbook-air"):
    return LastRun(date, device, ver, "r0", "s", "f", status, None if status == "ok" else "extract")


@pytest.fixture
def steps_mod(monkeypatch):
    """테스트용 단계 모듈 sbtest_steps."""
    mod = ModuleType("sbtest_steps")
    mod.calls = []
    monkeypatch.setitem(sys.modules, "sbtest_steps", mod)

    def make(name, fn=None):
        def step(ctx):
            mod.calls.append((name, ctx.lock.expires_at))
            if fn is not None:
                return fn(ctx)
            return StepResult("ok", f"{name} 끝")
        setattr(mod, name, step)
        return (name, f"sbtest_steps:{name}")
    mod.make = make
    return mod


def test_skips_when_done_today(env):
    write_last_run(env.cfg, _lr())
    r = env.run()
    assert r.status == "done-today"
    assert local_get(env.cfg, "done", env.home) == TODAY and not env.lock_exists() and env.messages() == []


def test_old_version_notifies_once(env):
    write_last_run(env.cfg, _lr(date="2026-12-06", ver="9.0.0"))
    assert env.run().status == "old-version"
    assert env.run().status == "old-version"
    msgs = env.messages()
    assert len(msgs) == 1 and "9.0.0" in msgs[0]["text"] and "install-app.sh" in msgs[0]["text"]


def test_no_access_silent(env):
    write_last_run(env.cfg, _lr(date="2026-12-06"))
    env.access_result = Access("pending", "앞 probe 없음")
    assert env.run().status == "no-access"
    assert env.messages() == [] and read_last_run(env.cfg).date == "2026-12-06" and not env.lock_exists()


def test_upload_stuck_notifies_once(env):
    """3시간(잠자기 틈 제외) 넘게 접근 판정이 안 되면 하루 한 번 알린다."""
    env.access_result = Access("pending", "업로드되지 않음(x 쓴 probe)")
    for i in range(40):  # 5분마다 깨움 → 3시간 15분
        assert env.run(now=NOW + timedelta(minutes=5 * i)).status == "no-access"
    msgs = env.messages()
    assert len(msgs) == 1 and "3.0시간째" in msgs[0]["text"] and "mac-mini-seongmin" in msgs[0]["text"]
    assert "업로드되지 않음" in msgs[0]["text"]


def test_busy_silent(env):
    write_json(env.brain / "state" / "lock", {"v": 1, "token": "other", "holder": "bot", "device": "macbook-air",
                                              "pid": 1, "acquired_at": NOW.isoformat(),
                                              "expires_at": (NOW + timedelta(minutes=5)).isoformat()})
    assert env.run().status == "busy"
    assert env.messages() == [] and json.loads((env.brain / "state" / "lock").read_text())["token"] == "other"


def test_stub_run_writes_last_run(env):
    r = env.run(steps=routine.STEPS)
    assert r.status == "ran"
    lr = read_last_run(env.cfg)
    assert lr.status == "ok" and lr.device == "mac-mini-seongmin" and lr.sb_version == sb.__version__ and lr.date == TODAY
    assert lr.failed_step is None and lr.run_id == "20261207T100000-mac-mini-seongmin"
    assert local_get(env.cfg, "done", env.home) == TODAY and not env.lock_exists()
    assert not (env.brain / "reports" / f"{TODAY}.md").exists() and env.messages() == []
    log = env.log_text()
    for name, _ in routine.STEPS:
        assert f"단계 {name}" in log
    assert "단계 extract: ok 새 수집함 없음" in log  # 2a가 채움. 수집함이 비면 아무것도 쓰지 않는다
    assert "단계 sessions: ok 옮긴 세션 0개" in log


def test_steps_in_order_with_refresh(env, steps_mod):
    steps = [steps_mod.make(n) for n in ("one", "two", "three")]
    assert env.run(steps=steps).status == "ran"
    names = [c[0] for c in steps_mod.calls]
    expires = [c[1] for c in steps_mod.calls]
    assert names == ["one", "two", "three"]
    assert expires == [NOW + timedelta(minutes=i, seconds=routine.ROUTINE_TTL) for i in (1, 2, 3)]


def test_step_failure(env, steps_mod):
    def boom(ctx):
        raise RuntimeError("터짐")
    steps = [steps_mod.make("one"), steps_mod.make("two", boom), steps_mod.make("three")]
    r = env.run(steps=steps)
    assert r.status == "failed" and "two" in r.reason
    assert [c[0] for c in steps_mod.calls] == ["one", "two"]
    lr = read_last_run(env.cfg)
    assert lr.status == "failed" and lr.failed_step == "two"
    assert local_get(env.cfg, "failed", env.home) == TODAY and local_get(env.cfg, "done", env.home) is None
    assert not env.lock_exists()
    fails = [m for m in env.messages() if m["op"] == "text" and "멈춤" in m["text"]]
    assert len(fails) == 1 and "two" in fails[0]["text"] and "RuntimeError: 터짐" in fails[0]["text"]
    md = (env.brain / "reports" / f"{TODAY}.md").read_text()
    assert "- 실패: two (RuntimeError: 터짐)" in md


def test_failed_today_not_retried(env, steps_mod):
    def boom(ctx):
        raise RuntimeError("x")
    steps = [steps_mod.make("one", boom)]
    assert env.run(steps=steps).status == "failed"
    assert env.run(steps=steps).status == "failed-today"
    ok_steps = [steps_mod.make("two")]
    assert env.run(steps=ok_steps, force=True).status == "ran"
    assert read_last_run(env.cfg).status == "ok"


def test_force_reruns_done_today(env, steps_mod):
    write_last_run(env.cfg, _lr())
    assert env.run(steps=[steps_mod.make("one")], force=True).status == "ran"
    assert [c[0] for c in steps_mod.calls] == ["one"]


def _applied(title, type_="lesson"):
    return Applied("create", f"id-{title}", f"base/{title}.md", None, None, title, type_)


def test_report_sent_with_thread(env, steps_mod):
    (env.brain / "inbox" / "s.jsonl").write_text("x" * 1_500_000)

    def add(ctx):
        ctx.report.add("extract", _applied("A", "observation"), "이유")
        return StepResult("ok")
    assert env.run(steps=[steps_mod.make("one", add)]).status == "ran"
    md = (env.brain / "reports" / f"{TODAY}.md").read_text()
    assert "1. [[A]] — 이유" in md
    msgs = env.messages()
    assert [m["op"] for m in msgs] == ["text", "file"]
    assert msgs[0]["text"].startswith("📒 Second Brain (개인) 12/7") and "수집함 1.5MB" in msgs[0]["text"]
    assert msgs[1]["thread"] == "file-1" and msgs[1]["path"].endswith(f"reports/{TODAY}.md")
    data = json.loads((env.brain / "state" / "reports" / f"{TODAY}.json").read_text())
    assert data["message_refs"] == ["file-1"]


def _question(qid="demote-20261207-ab12"):
    return Question(qid, "demote", "X를 내릴까요?", (("yes", "내림"), ("no", "그대로")), {"note_id": "n"})


def test_questions_sent_and_saved(env, steps_mod):
    def ask(ctx):
        ctx.questions.append(_question())
        return StepResult("ok")
    assert env.run(steps=[steps_mod.make("one", ask)]).status == "ran"
    asks = [m for m in env.messages() if m["op"] == "ask"]
    assert len(asks) == 1 and asks[0]["question"]["qid"] == "demote-20261207-ab12"
    data = json.loads((env.brain / "state" / "questions" / "demote-20261207-ab12.json").read_text())
    assert data["status"] == "open" and data["asked"] == [TODAY]


def test_open_question_reasked(env, steps_mod):
    save_question(env.cfg, _question("demote-20261206-zz99"), "2026-12-06")
    assert env.run(steps=[steps_mod.make("one")]).status == "ran"
    asks = [m for m in env.messages() if m["op"] == "ask"]
    assert len(asks) == 1
    data = json.loads((env.brain / "state" / "questions" / "demote-20261206-zz99.json").read_text())
    assert data["asked"] == ["2026-12-06", TODAY]
    assert env.run(steps=[steps_mod.make("two")], force=True).status == "ran"
    assert len([m for m in env.messages() if m["op"] == "ask"]) == 1  # 같은 날 두 번 묻지 않는다


def test_ping_failure(env, steps_mod):
    env.ping_error = LlmError("로그인 필요")
    r = env.run(steps=[steps_mod.make("one")])
    assert r.status == "failed" and r.reason.startswith("ping")
    assert steps_mod.calls == []
    assert any("ping에서 멈춤" in m.get("text", "") for m in env.messages())
    assert read_last_run(env.cfg).failed_step == "ping" and not env.lock_exists()


def test_fetch_failure(env, steps_mod):
    r = env.run(steps=[steps_mod.make("one")], fetch_tree=lambda roots, budget, suffix: (0, 2, True))
    assert r.status == "no-access" and "내려받기" in r.reason and steps_mod.calls == []  # 리뷰 3-7


def test_lint_weekly(env, steps_mod):
    lint = steps_mod.make("lint")
    write_json(env.brain / "state" / "last-lint.json", {"v": 1, "date": "2026-12-04"})
    assert env.run(steps=[lint]).status == "ran"
    assert steps_mod.calls == []
    write_json(env.brain / "state" / "last-lint.json", {"v": 1, "date": "2026-11-29"})
    assert env.run(steps=[lint], force=True).status == "ran"
    assert [c[0] for c in steps_mod.calls] == ["lint"]
    assert json.loads((env.brain / "state" / "last-lint.json").read_text())["date"] == TODAY


def test_conflict_copies_found(tmp_path):
    brain = tmp_path / "brain"
    for rel in ("base/a 2.md", "base/a.md", "inbox/x 2.jsonl", "inbox/x.jsonl", "base/Conflict_b.md",
                "reports/2026-12-07.md", "base/a2.md", "base/note (2).md", "archive/z 2.md", "archive/z.md",
                "base/Python 3.md", "important/Swift 6.md", "base/Untitled 1.md", "state/lock 2", "state/lock"):
        (brain / rel).parent.mkdir(parents=True, exist_ok=True)
        (brain / rel).write_text("x")
    # 리뷰 1-2: " N"을 뗀 원본이 같은 폴더에 있을 때만 사본 모양이다 ("Python 3.md"는 정상 노트)
    # carryover nit 3 (2c): id 없는 노트 폴더 .md(목록 파일·메모)는 노트가 아닌 파일처럼 이름 모양이면 "사본"
    assert find_conflicts(brain) == [("base/Conflict_b.md", "사본"), ("base/a 2.md", "사본"),
                                     ("inbox/x 2.jsonl", "사본"), ("state/lock 2", "사본")]


def _n(note_id):
    return f"---\nid: {note_id}\ntype: lesson\ntier: base\nsummary: s\n---\n"


@pytest.mark.parametrize("files,expected", [
    ({"base/index.md": "# 단기기억\n", "base/index 2.md": "# 단기기억\n"}, [("base/index 2.md", "사본")]),
    ({"important/index.md": "# 장기기억\n", "important/index 2.md": "# 장기기억\n"},
     [("important/index 2.md", "사본")]),
    ({"base/a.md": _n("X"), "base/a 2.md": _n("X")}, [("base/a 2.md", "사본")]),
    ({"base/a.md": _n("X"), "base/a 2.md": _n("Y")}, [("base/a 2.md", "의심")]),
    ({"base/a.md": _n("X"), "base/a 2.md": "메모\n"}, [("base/a 2.md", "사본")]),
    ({"base/a.md": "---\nid: [\n", "base/a 2.md": _n("X")}, [("base/a 2.md", "의심")]),   # 원본을 읽지 못함
    ({"base/a.md": _n("X"), "base/a 2.md": "---\nid: [\n"}, [("base/a 2.md", "의심")]),   # 사본을 읽지 못함
    ({"base/Conflict_a.md": "메모\n"}, [("base/Conflict_a.md", "사본")]),
])
def test_find_conflicts_idless_md_table(tmp_path, files, expected):
    """불변식: id가 없는(읽은) .md의 판정은 노트가 아닌 파일과 같다(이름 모양만). 읽지 못한 것은 노트일 수 있어 의심."""
    brain = tmp_path / "brain"
    for rel, text in files.items():
        (brain / rel).parent.mkdir(parents=True, exist_ok=True)
        (brain / rel).write_text(text)
    assert find_conflicts(brain) == expected


def test_conflicts_step_notes_report(env):
    (env.brain / "base" / "a 2.md").write_text("---\nid: n1\ntype: lesson\ntier: base\nsummary: s\n---\n")
    (env.brain / "base" / "a.md").write_text("---\nid: n1\ntype: lesson\ntier: base\nsummary: s\n---\n")
    (env.brain / "base" / "b 2.md").write_text("---\nid: n2\ntype: lesson\ntier: base\nsummary: s\n---\n")
    (env.brain / "base" / "b.md").write_text("---\nid: n3\ntype: lesson\ntier: base\nsummary: s\n---\n")
    lines = []

    class Ctx:
        cfg = env.cfg
        store = NoteStore(env.brain, "run", NOW)
        log = staticmethod(lines.append)

        class report:
            notes = []

            @classmethod
            def note(cls, text):
                cls.notes.append(text)
    r = check_conflicts(Ctx)
    assert r.counts == {"conflicts": 1, "suspects": 1} and "base/a 2.md" in r.message
    assert Ctx.report.notes == ["충돌 사본 1개: base/a 2.md; 충돌 사본 의심 1개: base/b 2.md"]
    assert lines == ["충돌 사본: base/a 2.md", "충돌 사본 의심: base/b 2.md"]


def test_messenger_error_does_not_fail(env, steps_mod):
    class Broken:
        def send_text(self, text, thread=None):
            raise MessengerError("끊김")

        def send_file(self, path, comment="", thread=None):
            raise MessengerError("끊김")

        def ask(self, q, thread=None):
            raise MessengerError("끊김")

    def add(ctx):
        ctx.report.add("extract", _applied("A"), "r")
        ctx.questions.append(_question())
        return StepResult("ok")
    r = env.run(steps=[steps_mod.make("one", add)], messenger=Broken())
    assert r.status == "ran" and read_last_run(env.cfg).status == "ok"
    assert "메신저 오류(무시)" in env.log_text() and "질문을 보내지 못함" in env.log_text()


def test_run_dir_and_logs(env, steps_mod):
    env.run(steps=[steps_mod.make("one")])
    log = env.log_text()
    assert "접근 판정: ok (업로드됨)" in log and "ping: ok" in log and "단계 one: ok one 끝" in log
    assert "결과: ran" in log and "20261207T100000-mac-mini-seongmin" in log


def test_doctor_lines(env, monkeypatch):
    from types import SimpleNamespace
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    lines = routine.doctor(env.cfg, NOW, sb_home=env.home, access=env.access, ping=env.ping, run=fake_run)
    assert lines[0].startswith("OK 설정: personal/mac-mini-seongmin")
    assert any(l.startswith("OK 접근 판정: ok 업로드됨") for l in lines)
    assert any(l.startswith("OK claude -p: '# 장기기억'") for l in lines)
    assert all(l.startswith(("OK ", "FAIL ")) for l in lines)
    env.access_result = Access("pending", "앞 probe 없음")
    env.ping_error = LlmError("401")
    lines = routine.doctor(env.cfg, NOW, sb_home=env.home, access=env.access, ping=env.ping, run=fake_run)
    assert "FAIL 접근 판정: pending 앞 probe 없음 (지금 칸 -)" in lines and "FAIL claude -p: 401" in lines


def test_launchd_ping(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(routine, "SB_HOME", tmp_path)
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        if argv[1] == "submit":
            out = argv[argv.index("--out") + 1]
            (tmp_path / "logs").mkdir(exist_ok=True)
            with open(out, "w") as f:
                f.write("OK claude -p: '# 장기기억' (3 turns, $0.01)\n")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    cfg = Config("personal", "d", tmp_path / "brain", None)
    launcher = _fake_launcher(tmp_path)
    line = routine._launchd_ping(cfg, run=fake_run, sleep=lambda _: None, home=tmp_path)
    assert line == "OK launchd claude -p: '# 장기기억' (3 turns, $0.01)"
    assert calls[0][:5] == ["launchctl", "submit", "-l", "dev.second-brain.personal.doctor", "--"]
    assert calls[0][5] == str(launcher)  # LaunchAgent와 같은 길로 띄운다 (D91)
    assert "SB_DISABLE_HOOKS=1" in calls[0] and calls[-1] == ["launchctl", "remove", "dev.second-brain.personal.doctor"]


def test_launchd_ping_timeout(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(routine, "SB_HOME", tmp_path)
    clock = iter(range(0, 1000, 100))
    cfg = Config("personal", "d", tmp_path / "brain", None)
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    _fake_launcher(tmp_path)
    line = routine._launchd_ping(cfg, run=fake_run, sleep=lambda _: None, monotonic=lambda: next(clock),
                                 home=tmp_path)
    assert line.startswith("FAIL launchd") and calls[-1][1] == "remove" and "권한 확인 창" in line


def test_launchd_ping_hung_claude_mentions_permission_dialog(tmp_path, monkeypatch):
    """launchd 아래 claude -p 시간 초과는 대개 떠 있는 권한 확인 창 때문이다. 그 안내를 붙인다."""
    from types import SimpleNamespace
    monkeypatch.setattr(routine, "SB_HOME", tmp_path)

    def fake_run(argv, **kw):
        if argv[1] == "submit":
            (tmp_path / "logs").mkdir(exist_ok=True)
            Path(argv[argv.index("--out") + 1]).write_text("FAIL claude -p: claude -p가 120초 안에 끝나지 않음\n")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    _fake_launcher(tmp_path)
    line = routine._launchd_ping(Config("personal", "d", tmp_path / "brain", None), run=fake_run,
                                 sleep=lambda _: None, home=tmp_path)
    assert line.startswith("FAIL launchd claude -p: claude -p가 120초 안에 끝나지 않음")
    assert "권한 확인 창(sb-launcher)" in line


def _fake_launcher(home):
    from sb import launchd
    exe = launchd.launcher_path(home)
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text("#!/bin/sh\nexec \"$@\"\n")
    exe.chmod(0o755)
    return exe


def test_launchd_ping_without_launcher(tmp_path, monkeypatch):
    """sb-launcher가 없으면 submit하지 않고 sb install을 안내한다."""
    monkeypatch.setattr(routine, "SB_HOME", tmp_path)
    calls = []
    line = routine._launchd_ping(Config("personal", "d", tmp_path / "brain", None),
                                 run=lambda argv, **kw: calls.append(argv), home=tmp_path)
    assert line.startswith("FAIL launchd: 실행 파일이 없음") and "sb install" in line and calls == []


def test_launchd_ping_brain_blocked_says_how_to_grant(tmp_path, monkeypatch):
    """launchd 아래에서 brain을 못 읽으면(TCC) 어느 파일에 권한을 줄지 알려 준다."""
    from types import SimpleNamespace
    monkeypatch.setattr(routine, "SB_HOME", tmp_path)

    def fake_run(argv, **kw):
        if argv[1] == "submit":
            (tmp_path / "logs").mkdir(exist_ok=True)
            Path(argv[argv.index("--out") + 1]).write_text(
                "FAIL brain 읽기: PermissionError: [Errno 1] Operation not permitted\n")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    launcher = _fake_launcher(tmp_path)
    line = routine._launchd_ping(Config("personal", "d", tmp_path / "brain", None), run=fake_run,
                                 sleep=lambda _: None, home=tmp_path)
    assert line.startswith("FAIL launchd brain 읽기: PermissionError") and "전체 디스크 접근 권한" in line
    assert str(launcher) in line


def test_ping_only_line_checks_brain_before_ping(tmp_path, monkeypatch):
    """brain을 못 읽는 프로세스에서는 claude -p도 막혀 멈추므로 ping을 부르지 않는다."""
    brain = tmp_path / "brain"
    (brain / "important").mkdir(parents=True)
    cfg = Config("personal", "d", brain, None)
    pinged = []
    from types import SimpleNamespace

    def ping(root):
        pinged.append(root)
        return SimpleNamespace(data={"first_line": "# 장기기억"}, num_turns=3, cost_usd=0.01)
    line = routine._ping_only_line(cfg, ping)
    assert line.startswith("FAIL brain 읽기: FileNotFoundError") and pinged == []
    (brain / "important" / "index.md").write_text("# 장기기억\n", encoding="utf-8")
    assert routine._ping_only_line(cfg, ping).startswith("OK claude -p: '# 장기기억'") and pinged == [brain]

    def blocked(*a, **k):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(Path, "read_bytes", blocked)
    assert routine._ping_only_line(cfg, ping).startswith("FAIL brain 읽기: PermissionError")


# ---- 리뷰 1 ----

def test_conflict_only_run_writes_report(env):
    """리뷰 1-1: 다른 단계가 모두 비어도 충돌 사본은 보고 노트와 메시지로 나간다."""
    (env.brain / "base" / "a 2.md").write_text("---\nid: n1\ntype: lesson\ntier: base\nsummary: s\n---\n")
    (env.brain / "base" / "a.md").write_text("---\nid: n1\ntype: lesson\ntier: base\nsummary: s\n---\n")
    assert env.run(steps=routine.STEPS).status == "ran"
    md = (env.brain / "reports" / f"{TODAY}.md").read_text()
    assert "충돌 사본 1개: base/a 2.md" in md
    texts = [m["text"] for m in env.messages() if m["op"] == "text"]
    assert len(texts) == 1 and "⚠️ 충돌 사본 1개: base/a 2.md" in texts[0]


@pytest.fixture
def stuck(monkeypatch):
    """멈춘 마운트 흉내: gate.wait()에서 테스트가 끝날 때까지 막힌다. 저장소 I/O 예산을 0.2초로 줄인다."""
    gate = threading.Event()
    monkeypatch.setattr(routine, "IO_BUDGET", 0.2)
    yield gate
    gate.set()


def _second_read_blocks(monkeypatch, gate, exc=None):
    real = routine.read_last_run
    calls = []

    def fake(cfg):
        calls.append(1)
        if len(calls) >= 2:
            if exc is not None:
                raise exc
            gate.wait()
        return real(cfg)
    monkeypatch.setattr(routine, "read_last_run", fake)


@pytest.mark.parametrize("exc", [None, OSError("Resource deadlock avoided")])
def test_second_last_run_read_stuck(env, steps_mod, monkeypatch, stuck, exc):
    """리뷰 1-3: lock을 잡은 뒤 last-run을 못 읽으면 lock을 풀고 no-access. 저장소에 더 쓰지 않는다."""
    _second_read_blocks(monkeypatch, stuck, exc)
    r = env.run(steps=[steps_mod.make("one")])
    assert r.status == "no-access" and "last-run" in r.reason
    assert steps_mod.calls == [] and not env.lock_exists()
    assert not (env.brain / "state" / "last-run.json").exists()
    assert list((env.brain / "reports").iterdir()) == [] and not (env.brain / "state" / "reports").exists()
    assert local_get(env.cfg, "failed", env.home) is None and local_get(env.cfg, "done", env.home) is None


def test_acquire_stuck(env, steps_mod, monkeypatch, stuck):
    """리뷰 1-3: lock 잡기도 시간 제한 안에서 한다."""
    monkeypatch.setattr(routine, "acquire", lambda *a, **kw: stuck.wait())
    r = env.run(steps=[steps_mod.make("one")])
    assert r.status == "no-access" and "lock" in r.reason and steps_mod.calls == []
    assert local_get(env.cfg, "failed", env.home) is None


def test_finish_stops_writing_when_storage_stuck(env, steps_mod, monkeypatch, stuck):
    """리뷰 1-3: 끝내기 중 저장소가 멈추면 남은 저장소 쓰기를 건너뛰고 로컬 로그만 남긴다."""
    def add(ctx):
        ctx.report.add("extract", _applied("A"), "r")
        return StepResult("ok")
    monkeypatch.setattr(routine.Report, "write", lambda self: stuck.wait())
    wrote = []
    monkeypatch.setattr(routine, "write_last_run", lambda cfg, lr: wrote.append(lr))
    r = env.run(steps=[steps_mod.make("one", add)])
    assert r.status == "no-access" and "저장소" in r.reason  # 기록을 못 남겼으니 다시 볼 상태 (리뷰 4-A)
    assert wrote == [] and env.messages() == []
    assert local_get(env.cfg, "failed", env.home) is None and local_get(env.cfg, "done", env.home) is None
    assert "저장소가 응답하지 않아" in env.log_text()


def test_step_storage_timeout_skips_finish_writes(env, steps_mod, monkeypatch, stuck):
    """단계 사이 lock 갱신이 멈추면 끝내기에서 저장소에 쓰지 않는다."""
    wrote = []
    monkeypatch.setattr(routine, "write_last_run", lambda cfg, lr: wrote.append(lr))
    monkeypatch.setattr(routine.Lock, "refresh", lambda self, now: stuck.wait())
    r = env.run(steps=[steps_mod.make("one")])
    assert r.status == "no-access" and steps_mod.calls == [] and wrote == []
    assert local_get(env.cfg, "failed", env.home) is None


def test_null_messenger_ref_not_used(env, steps_mod, tmp_path):
    """리뷰 1-8: NullMessenger의 ref ""를 진짜 ref로 쓰지 않는다."""
    def add(ctx):
        ctx.report.add("extract", _applied("A"), "r")
        return StepResult("ok")
    log_dir = tmp_path / "nm"
    assert env.run(steps=[steps_mod.make("one", add)], messenger=NullMessenger(log_dir)).status == "ran"
    data = json.loads((env.brain / "state" / "reports" / f"{TODAY}.json").read_text())
    assert data["message_refs"] == []
    ops = [l.split(" ", 2)[1] for l in (log_dir / "messenger.log").read_text().splitlines()]
    assert ops == ["text"]


def test_last_lint_write_failure_is_lint_failure(env, steps_mod, monkeypatch):
    """리뷰 1-9: last-lint.json 쓰기 실패는 prepare가 아니라 lint 실패다."""
    real = routine.write_json

    def fake(path, data):
        if path.name == "last-lint.json":
            raise OSError("쓰지 못함")
        real(path, data)
    monkeypatch.setattr(routine, "write_json", fake)
    r = env.run(steps=[steps_mod.make("lint")])
    assert r.status == "failed" and r.reason.startswith("lint:")


def test_upload_unknown_alert_names_cause(env):
    """리뷰 1-5: 클라우드 파일이 아니면 알림이 그 원인(reason)을 그대로 말한다."""
    env.access_result = Access("pending", "클라우드 파일이 아님(업로드 상태를 읽을 수 없음)")
    for i in range(40):
        env.run(now=NOW + timedelta(minutes=5 * i))
    msgs = env.messages()
    assert len(msgs) == 1 and "클라우드 파일이 아님" in msgs[0]["text"] and "brain 경로" in msgs[0]["text"]
    lines = routine.doctor(env.cfg, NOW, sb_home=env.home, access=env.access, ping=env.ping,
                           run=lambda *a, **kw: __import__("types").SimpleNamespace(returncode=0))
    line = [l for l in lines if "접근 판정" in l][0]
    assert "클라우드 파일이 아님" in line
    assert any(l.startswith("FAIL 다시 보는 중: routine-access") for l in lines)


def test_doctor_stuck_reads(env, monkeypatch, stuck):
    """리뷰 1-4: lock·last-run 읽기가 막혀도 doctor는 FAIL 줄을 내고 끝난다."""
    from types import SimpleNamespace
    monkeypatch.setattr(routine, "read_json", lambda path: stuck.wait())
    monkeypatch.setattr(routine, "read_last_run", lambda cfg: stuck.wait())
    lines = routine.doctor(env.cfg, NOW, sb_home=env.home, access=env.access, ping=env.ping,
                           run=lambda *a, **kw: SimpleNamespace(returncode=0))
    assert any(l.startswith("FAIL lock을") and "0.2초" in l for l in lines)
    assert any(l.startswith("FAIL last-run을") and "0.2초" in l for l in lines)


def test_status_stuck_reads(env, monkeypatch, stuck, capsys):
    import sb.state
    from sb import cli
    monkeypatch.setattr(sb.state, "read_json", lambda path: stuck.wait())
    monkeypatch.setattr(sb.state, "read_last_run", lambda cfg: stuck.wait())
    assert cli._routine_status(env.cfg) == 0
    out = capsys.readouterr().out
    assert "last-run: 0.2초 안에 읽지 못함" in out and "lock: 0.2초 안에 읽지 못함" in out


# ---- 리뷰 2 ----

def test_inbox_size_timeout_does_not_fail(env, steps_mod, monkeypatch, stuck):
    """리뷰 2-2: 수집함 크기를 못 재도 정상 실행은 정상으로 끝난다."""
    def add(ctx):
        ctx.report.add("extract", _applied("A"), "r")
        return StepResult("ok")
    monkeypatch.setattr(routine, "_inbox_bytes", lambda root: stuck.wait())
    r = env.run(steps=[steps_mod.make("one", add)])
    assert r.status == "ran" and read_last_run(env.cfg).status == "ok"
    texts = [m["text"] for m in env.messages() if m["op"] == "text"]
    assert len(texts) == 1 and "수집함 알 수 없음" in texts[0]
    assert local_get(env.cfg, "done", env.home) == TODAY


def test_conflict_scan_stuck(env, monkeypatch, stuck):
    """리뷰 2-5: 충돌 사본 찾기(os.walk)가 막히면 stuck 경로(저장소에 더 쓰지 않음)를 탄다."""
    monkeypatch.setattr(routine, "SCAN_BUDGET", 0.2)
    monkeypatch.setattr(routine, "find_conflicts", lambda root, store=None: stuck.wait())
    wrote = []
    monkeypatch.setattr(routine, "write_last_run", lambda cfg, lr: wrote.append(lr))
    r = env.run(steps=[("conflicts", "sb.routine:check_conflicts")])
    assert r.status == "no-access" and r.reason.startswith("conflicts:") and wrote == []
    assert local_get(env.cfg, "failed", env.home) is None


def test_lint_due_read_stuck(env, steps_mod, monkeypatch, stuck):
    """리뷰 2-5: last-lint 읽기가 막혀도 붙잡히지 않는다."""
    monkeypatch.setattr(routine, "_lint_due", lambda cfg, today: stuck.wait())
    wrote = []
    monkeypatch.setattr(routine, "write_last_run", lambda cfg, lr: wrote.append(lr))
    r = env.run(steps=[steps_mod.make("lint")])
    assert r.status == "no-access" and r.reason.startswith("lint:") and steps_mod.calls == [] and wrote == []


def test_lint_skipped_not_recorded(env, steps_mod):
    """리뷰 2-7: lint가 skipped(stub)면 last-lint를 쓰지 않는다."""
    lint = steps_mod.make("lint", lambda ctx: StepResult("skipped", "아직 없음"))
    assert env.run(steps=[lint]).status == "ran"
    assert not (env.brain / "state" / "last-lint.json").exists()


def test_messenger_build_failure_warns(env, steps_mod, monkeypatch):
    """리뷰 2-6: 메신저를 만들지 못하면 조용히 대체하지 않고 루틴 로그에 WARN을 남긴다."""
    def broken(cfg, log_dir):
        raise MessengerError("Slack 메신저를 불러오지 못함: No module named 'slack_sdk'")
    monkeypatch.setattr(routine, "get_messenger", broken)
    assert env.run(steps=[steps_mod.make("one")], messenger=None).status == "ran"
    assert "WARN 메신저를 만들지 못함" in env.log_text() and "slack_sdk" in env.log_text()



# ---- 리뷰 3 ----

def test_broken_question_file_does_not_drop_new_questions(env, steps_mod):
    """리뷰 3-2: 질문 파일 하나가 깨져도 오늘의 새 질문은 보낸다."""
    folder = env.brain / "state" / "questions"
    folder.mkdir(parents=True)
    (folder / "demote-20261206-bad1.json").write_text(json.dumps({"qid": "demote-20261206-bad1", "status": "open"}))

    def ask(ctx):
        ctx.questions.append(_question())
        return StepResult("ok")
    assert env.run(steps=[steps_mod.make("one", ask)]).status == "ran"
    asks = [m for m in env.messages() if m["op"] == "ask"]
    assert [a["question"]["qid"] for a in asks] == ["demote-20261207-ab12"]
    assert "WARN 질문 파일을 건너뜀" in env.log_text()


def test_new_question_saved_before_ask(env, steps_mod):
    """리뷰 3-3: 보내기 전에 저장한다. 보내기가 실패하면 다음 실행에서 다시 보낸다."""
    class Flaky(FileMessenger):
        fail = True

        def ask(self, q, thread=None):
            if Flaky.fail:
                raise MessengerError("끊김")
            return super().ask(q, thread=thread)

    def ask(ctx):
        ctx.questions.append(_question())
        return StepResult("ok")
    assert env.run(steps=[steps_mod.make("one", ask)], messenger=Flaky(env.out)).status == "ran"
    data = json.loads((env.brain / "state" / "questions" / "demote-20261207-ab12.json").read_text())
    assert data["status"] == "open" and data["asked"] == []
    Flaky.fail = False
    assert env.run(steps=[steps_mod.make("two")], messenger=Flaky(env.out), force=True).status == "ran"
    data = json.loads((env.brain / "state" / "questions" / "demote-20261207-ab12.json").read_text())
    assert data["asked"] == [TODAY] and len([m for m in env.messages() if m["op"] == "ask"]) == 1


def test_second_run_keeps_first_message_ref(env, steps_mod):
    """리뷰 3-4: 같은 날 두 번째 실행이 앞 보고 메시지 ref를 덮어쓰지 않는다."""
    from sb.report import find_by_message_ref

    def add(title):
        def f(ctx):
            ctx.report.add("extract", _applied(title), "r")
            return StepResult("ok")
        return f
    env.run(steps=[steps_mod.make("one", add("A"))])
    env.run(steps=[steps_mod.make("two", add("B"))], force=True)
    data = json.loads((env.brain / "state" / "reports" / f"{TODAY}.json").read_text())
    assert data["message_refs"] == ["file-1", "file-3"]
    assert find_by_message_ref(env.cfg, "file-1") == TODAY and find_by_message_ref(env.cfg, "file-3") == TODAY


def test_fetch_failure_retried_next_kick(env, steps_mod):
    """리뷰 3-7(매니저 결정): 내려받기 실패·시간 초과는 저장소가 아직 준비되지 않은 것. failed를 남기지 않는다."""
    for result in [(0, 2, True), (3, 0, False)]:
        r = env.run(steps=[steps_mod.make("one")], fetch_tree=lambda roots, budget, suffix, res=result: res)
        assert r.status == "no-access" and "내려받기" in r.reason and steps_mod.calls == []
        assert local_get(env.cfg, "failed", env.home) is None and not env.lock_exists()
        assert not (env.brain / "state" / "last-run.json").exists() and env.messages() == []
        assert not (env.brain / "reports" / f"{TODAY}.md").exists()
    def boom(roots, budget, suffix):
        raise OSError("Resource deadlock avoided")
    assert env.run(steps=[steps_mod.make("one")], fetch_tree=boom).status == "no-access"
    assert env.run(steps=[steps_mod.make("one")]).status == "ran"


def test_old_version_sets_local_mark(env):
    """리뷰 3-10: old-version이면 로컬 표시를 남겨 hook이 깨우지 않게 한다."""
    from sb import __version__
    write_last_run(env.cfg, _lr(date="2026-12-06", ver="9.0.0"))
    assert env.run().status == "old-version"
    assert local_get(env.cfg, "old-version", env.home) == f"{TODAY} {__version__}"


def test_doctor_does_not_record_probe_state(env):
    """리뷰 3-9: doctor는 probe 판정 상태를 바꾸지 않는 모드로 본다."""
    seen = []

    def access(cfg, now, sb_home, record=True):
        seen.append(record)
        return Access("ok", "업로드됨")
    from types import SimpleNamespace
    routine.doctor(env.cfg, NOW, sb_home=env.home, access=access, ping=env.ping,
                   run=lambda *a, **kw: SimpleNamespace(returncode=0))
    assert seen == [False]


# ---- 리뷰 4 ----

def test_ctx_llm_signature(env, steps_mod, monkeypatch):
    """리뷰 4-7 불변식: ctx.llm은 model·max_turns·timeout만 받고, brain_root·log는 루틴이 정한다."""
    import inspect
    seen = []
    monkeypatch.setattr(routine.llm, "run_json", lambda prompt, schema, **kw: seen.append(kw) or "r")
    results = {}

    def use(ctx):
        params = inspect.signature(ctx.llm).parameters
        results["params"] = sorted(params)
        assert ctx.llm("p", {}, model="haiku", max_turns=3, timeout=5) == "r"
        assert ctx.llm("p", {}) == "r"
        for bad in ({"brain_root": "/x"}, {"log": print}, {"run": None}):
            try:
                ctx.llm("p", {}, **bad)
            except TypeError:
                continue
            raise AssertionError(f"{bad}를 받아들임")
        return StepResult("ok")
    assert env.run(steps=[steps_mod.make("one", use)]).status == "ran"
    assert results["params"] == ["max_turns", "model", "prompt", "schema", "timeout"]
    assert seen[0]["model"] == "haiku" and seen[0]["brain_root"] == env.brain and callable(seen[0]["log"])
    assert seen[1]["model"] == routine.llm.DEFAULT_MODEL and seen[1]["max_turns"] == routine.llm.DEFAULT_MAX_TURNS


# ---- 리뷰 4-A 불변식: "다음 깨우기에 다시 본다"로 끝나는 모든 경로는 같은 기한과 알림을 가진다 ----
# 원인이 이어지는 동안: 상태는 no-access/busy, 로컬 failed·last-run·보고를 남기지 않고, 기한을 넘기면 하루 한 번 알린다.
# 원인이 풀리면: 정상 실행되고 기다림 기록이 모두 지워진다.

def _cause_last_run(env, mp, on):
    real = routine.read_last_run

    def fake(cfg):
        if on[0]:
            raise OSError("Resource deadlock avoided")
        return real(cfg)
    mp.setattr(routine, "read_last_run", fake)
    return {}


def _cause_access(env, mp, on):
    env.access = lambda cfg, now, sb_home, record=True: (Access("pending", "업로드되지 않음(x 쓴 probe)") if on[0]
                                                         else Access("ok", "업로드됨"))
    return {}


def _cause_lock(env, mp, on):
    real = routine.acquire

    def fake(*a, **kw):
        if on[0]:
            raise OSError("Operation timed out")
        return real(*a, **kw)
    mp.setattr(routine, "acquire", fake)
    return {}


def _cause_busy(env, mp, on):
    real = routine.acquire

    def fake(*a, **kw):
        if on[0]:
            raise routine.LockBusy({"holder": "bot", "device": "macbook-air", "expires_at": "-"})
        return real(*a, **kw)
    mp.setattr(routine, "acquire", fake)
    return {}


def _cause_fetch(env, mp, on):
    return {"fetch_tree": lambda roots, budget, suffix: (0, 2, True) if on[0] else (3, 0, True)}


def _cause_storage(env, mp, on):
    real = routine.Lock.refresh

    def fake(self, now):
        if on[0]:
            raise routine.StorageTimeout("lock 갱신: 0.2초 안에 끝나지 않음")
        return real(self, now)
    mp.setattr(routine.Lock, "refresh", fake)
    return {}


RETRY_CAUSES = {"last-run": _cause_last_run, "access": _cause_access, "lock": _cause_lock, "busy": _cause_busy,
                "fetch": _cause_fetch, "storage": _cause_storage}


def test_retry_causes_cover_all_waits():
    assert set(RETRY_CAUSES) == set(routine.WAITS)


@pytest.mark.parametrize("key", sorted(RETRY_CAUSES))
def test_every_retry_path_has_deadline(env, steps_mod, monkeypatch, key):
    from sb import waits
    monkeypatch.setattr(waits, "DEADLINE", 30 * 60)
    on = [True]
    kw = RETRY_CAUSES[key](env, monkeypatch, on)
    what, hint = routine.WAITS[key]

    def alerts():
        return [m for m in env.messages() if what in m["text"]]
    for day, runs in ((0, 12), (1, 3)):  # 첫날 1시간, 다음 날 15분
        for i in range(runs):
            r = env.run(steps=[steps_mod.make("one")], now=NOW + timedelta(days=day, minutes=5 * i), **kw)
            assert r.status in routine.RETRY_STATUSES, (key, r)
            assert local_get(env.cfg, "failed", env.home) is None and local_get(env.cfg, "done", env.home) is None
            assert not (env.brain / "state" / "last-run.json").exists()
        assert len(alerts()) == day + 1, (key, day, env.messages())  # 기한을 넘긴 날마다 꼭 한 번
    assert hint in alerts()[0]["text"] and "mac-mini-seongmin" in alerts()[0]["text"]
    assert [w.key for w in waits.all_waits(env.cfg, sb_home=env.home)] == [f"routine-{key}"]
    on[0] = False
    r = env.run(steps=[steps_mod.make("one")], now=NOW + timedelta(days=1, hours=1), **kw)
    assert r.status == "ran", r
    assert waits.all_waits(env.cfg, sb_home=env.home) == []  # 풀리면 기다림이 끝난다


def test_retry_status_only_through_retry(env):
    """no-access·busy는 retry()로만 낼 수 있다 (기한 없는 다시 보기를 구조로 막음)."""
    import inspect
    src = inspect.getsource(routine.run)
    assert 'outcome("no-access"' not in src and 'outcome("busy"' not in src


def test_late_acquire_is_released(env, steps_mod, monkeypatch):
    """리뷰 5-3: lock 잡기가 시간 초과된 뒤 늦게 성공하면, 그 lock(저장소 lock과 같은 기기 flock)을 worker가 푼다."""
    import threading

    from sb.lock import local_lock
    gate, finished = threading.Event(), threading.Event()
    real = routine.acquire

    def slow(*a, **kw):
        gate.wait()
        try:
            return real(*a, **kw)
        finally:
            finished.set()
    monkeypatch.setattr(routine, "IO_BUDGET", 0.05)
    monkeypatch.setattr(routine, "acquire", slow)
    r = env.run(steps=[steps_mod.make("one")])
    assert r.status == "no-access" and "lock" in r.reason
    gate.set()
    assert finished.wait(2)
    from sb.lock import LockBusy
    free = False
    for _ in range(200):  # on_late(worker)가 끝나기를 잠깐 기다린다
        try:
            local_lock("personal", env.home).close()  # 같은 기기 flock이 풀렸다
            free = not env.lock_exists()
        except LockBusy:
            free = False
        if free:
            break
        threading.Event().wait(0.01)
    assert free and not env.lock_exists()


@pytest.mark.parametrize("failing", ["observe", "clear"])
@pytest.mark.parametrize("key", sorted(RETRY_CAUSES) + ["ran"])
def test_waits_failure_never_changes_outcome(env, steps_mod, monkeypatch, key, failing):
    """리뷰 5-4: 기다림 기록을 쓰거나 지우지 못해도 실행 결과는 같고, 로그에 남는다."""
    from sb import waits

    def boom(*a, **kw):
        raise PermissionError("로컬 쓰기 거부")
    kw = RETRY_CAUSES[key](env, monkeypatch, [True]) if key != "ran" else {}
    monkeypatch.setattr(waits, failing, boom)
    r = env.run(steps=[steps_mod.make("one")], **kw)
    assert r.status == ("ran" if key == "ran" else "busy" if key == "busy" else "no-access"), r
    if (failing == "observe") == (key != "ran"):
        assert "기다림 기록을" in env.log_text()


def test_doctor_survives_unreadable_waits(env, monkeypatch):
    from sb import waits

    def boom(*a, **kw):
        raise PermissionError("읽기 거부")
    monkeypatch.setattr(waits, "all_waits", boom)
    lines = routine.doctor(env.cfg, NOW, sb_home=env.home, access=env.access, ping=env.ping,
                           run=lambda *a, **kw: __import__("types").SimpleNamespace(returncode=0))
    assert any(l.startswith("FAIL 다시 보는 상태를 읽지 못함") for l in lines)


# ---- 리뷰 5-5 불변식: 결과는 일이 어떻게 됐는지로 정한다. 진짜 실패는 끝내기에서 저장소가 멈춰도 숨지 않는다 ----

def _finish_stuck_at(monkeypatch, where):
    def stuck(*a, **kw):
        raise routine.StorageTimeout(f"{where}: 0.2초 안에 끝나지 않음")
    if where == "report":
        monkeypatch.setattr(routine.Report, "write", stuck)
    elif where == "last-run":
        monkeypatch.setattr(routine, "write_last_run", stuck)


@pytest.mark.parametrize("work", ["ok", "step-error", "step-storage"])
@pytest.mark.parametrize("finish", ["ok", "report", "last-run"])
def test_outcome_follows_work_not_recording(env, steps_mod, monkeypatch, work, finish):
    def body(ctx):
        ctx.report.add("extract", _applied("A"), "r")
        if work == "step-error":
            raise ValueError("LLM 응답이 깨짐")
        if work == "step-storage":
            raise routine.StorageTimeout("노트 쓰기: 0.2초 안에 끝나지 않음")
        return StepResult("ok")
    _finish_stuck_at(monkeypatch, finish)
    r = env.run(steps=[steps_mod.make("one", body)])
    failed_mark = local_get(env.cfg, "failed", env.home)
    if work == "step-error":
        assert r.status == "failed" and r.reason.startswith("one:")
        assert failed_mark == TODAY  # 진짜 실패: 오늘은 다시 하지 않는다(로컬 failed)
        assert any("one에서 멈춤" in m.get("text", "") for m in env.messages())
        assert ("남기지 못함" in r.reason) == (finish != "ok")
    elif work == "step-storage" or finish != "ok":
        assert r.status == "no-access" and failed_mark is None  # 저장소 때문: 다음 깨우기에 다시 본다
    else:
        assert r.status == "ran" and failed_mark is None and local_get(env.cfg, "done", env.home) == TODAY


# ---- 리뷰 6-1 불변식: 진짜 실패 알림은 꼭 한 번이고, 남기지 못한 것만 말한다 ----

@pytest.mark.parametrize("finish,missing", [
    ("ok", []), ("report", ["보고 노트", "last-run"]), ("last-run", ["last-run"]), ("report-error", ["보고 노트"]),
])
def test_failure_alert_once_and_accurate(env, steps_mod, monkeypatch, finish, missing):
    def body(ctx):
        ctx.report.add("extract", _applied("A"), "r")
        raise ValueError("LLM 응답이 깨짐")
    if finish == "report-error":
        def broken(self):
            raise OSError("쓰기 거부")
        monkeypatch.setattr(routine.Report, "write", broken)
    else:
        _finish_stuck_at(monkeypatch, finish)
    r = env.run(steps=[steps_mod.make("one", body)])
    assert r.status == "failed"
    alerts = [m["text"] for m in env.messages() if "one에서 멈춤" in m.get("text", "")]
    assert len(alerts) == 1, alerts
    for name in ("보고 노트", "last-run"):
        assert (name in alerts[0].split("깨짐)")[1]) == (name in missing), alerts[0]


# ---- 리뷰 6-6 불변식: 기다림을 기록하지 못해 기한을 잴 수 없으면 하루 한 번 알린다 ----

def test_unwritable_wait_record_alerts_once_per_day(env, monkeypatch):
    from sb import waits

    def boom(*a, **kw):
        raise PermissionError("로컬 쓰기 거부")
    monkeypatch.setattr(waits, "observe", boom)
    env.access_result = Access("pending", "업로드되지 않음(x 쓴 probe)")
    for day in (0, 1):
        for i in range(5):
            assert env.run(now=NOW + timedelta(days=day, minutes=5 * i)).status == "no-access"
        alerts = [m for m in env.messages() if "로컬 기록을 쓰지 못해" in m.get("text", "")]
        assert len(alerts) == day + 1


def test_unwritable_notice_marks_do_not_crash_or_spam(env, monkeypatch):
    """하루 한 번 표시조차 못 쓰면 알리지 않고 로그에 남긴다(매번 알리지 않음). 실행은 그대로 끝난다."""
    from sb import waits

    def boom(*a, **kw):
        raise PermissionError("로컬 쓰기 거부")
    monkeypatch.setattr(waits, "observe", boom)
    monkeypatch.setattr(routine, "once_per_day", boom)
    env.access_result = Access("pending", "업로드되지 않음(x 쓴 probe)")
    for i in range(3):
        assert env.run(now=NOW + timedelta(minutes=5 * i)).status == "no-access"
    assert env.messages() == [] and "알림 표시(wait-record)를 쓰지 못해" in env.log_text()


# ---- Works: 보고 스레드 방, 질문 글 ref, 같은 스레드에 다시 묻기 ----

from fake_works import FakeWorks  # noqa: E402
from sb.messenger import question_ref  # noqa: E402
from sb.messenger.works import WorksMessenger  # noqa: E402
from sb.messenger.works_msg import parse_key  # noqa: E402
from sb.state import read_json  # noqa: E402

WORKS_CONF = {"type": "works", "base": "https://works.example.invalid/v1.0/", "channel": "CH", "user": "UME",
              "sender": "USB"}


@pytest.fixture
def works_env(env):
    env.cfg = Config("work", "mac-mini-user", env.brain, WORKS_CONF)
    env.fake = FakeWorks()
    env.messenger = WorksMessenger(env.cfg, api=env.fake.api, wallclock=env.fake.now, sleep=env.fake.advance,
                                   sb_home=env.home)
    return env


def _works_question():
    return Question("demote-20261207-ab12", "demote", "X를 내릴까요?", (("demote", "내리기"), ("keep", "유지")),
                    {"note_id": "n"})


def test_works_report_records_thread_room(works_env, steps_mod):
    def add(ctx):
        ctx.report.add("extract", _applied("A"), "이유")
        return StepResult("ok")
    assert works_env.run(steps=[steps_mod.make("one", add)]).status == "ran"
    data = read_json(works_env.brain / "state" / "reports" / f"{TODAY}.json")
    (ref,) = data["message_refs"]
    assert data["thread_rooms"][ref] == works_env.fake.thread_room_of(parse_key(ref)[2])


def test_works_question_asked_once_then_reasked_in_thread(works_env, steps_mod):
    w = works_env
    q = _works_question()

    def ask(ctx):
        ctx.questions.append(q)
        return StepResult("ok")
    assert w.run(steps=[steps_mod.make("one", ask)]).status == "ran"
    ref, room = question_ref(w.cfg, q.qid)
    assert parse_key(ref)[1] == "CH" and room is None
    top = len(w.fake.room("CH"))
    assert w.run(steps=[steps_mod.make("two")], now=NOW + timedelta(days=1)).status == "ran"  # 답 없음
    assert len(w.fake.room("CH")) == top  # 새 최상위 글 없음(보고할 것도 없음)
    _, room = question_ref(w.cfg, q.qid)
    assert w.fake.room(room)[-1]["content"] == "@이름UME\n아직 답 없음 · 1. 내리기  2. 유지"
    assert question_ref(w.cfg, q.qid)[0] == ref


def test_file_messenger_question_ref_recorded(env, steps_mod):
    def ask(ctx):
        ctx.questions.append(_question())
        return StepResult("ok")
    assert env.run(steps=[steps_mod.make("one", ask)]).status == "ran"
    assert question_ref(env.cfg, "demote-20261207-ab12")[0] == "file-1"


def test_switch_to_works_asks_slack_question_fresh(works_env, steps_mod):
    w = works_env
    q = _works_question()
    from sb.messenger import record_question, set_question_ref
    record_question(w.cfg, q)
    set_question_ref(w.cfg, q.qid, ref="1765850000.000100")  # Slack 때 보낸 글
    assert w.run(steps=[steps_mod.make("one")]).status == "ran"
    ref, _ = question_ref(w.cfg, q.qid)
    assert parse_key(ref) is not None and "[질문 " in w.fake.room("CH")[-1]["content"]
