from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from types import ModuleType

import pytest

from sb import routine
from sb.config import Config
from sb.drive import Access
from sb.llm import LlmError, LlmResult
from sb.messenger import MessengerError, Question, save_question
from sb.messenger.file import FileMessenger
from sb.notes import Applied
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
        self.access_result = Access(True, "업로드됨")
        self.ping_error = None
        self.ticks = 0

    def access(self, cfg, now, sb_home):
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
    env.access_result = Access(False, "앞 probe 없음")
    assert env.run().status == "no-access"
    assert env.messages() == [] and read_last_run(env.cfg).date == "2026-12-06" and not env.lock_exists()


def test_upload_stuck_notifies_once(env):
    env.access_result = Access(False, "업로드되지 않음(x 쓴 probe)", stuck=True)
    assert env.run().status == "no-access"
    assert env.run().status == "no-access"
    msgs = env.messages()
    assert len(msgs) == 1 and "3시간" in msgs[0]["text"] and "mac-mini-seongmin" in msgs[0]["text"]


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
    assert lr.status == "ok" and lr.device == "mac-mini-seongmin" and lr.sb_version == "0.2.0" and lr.date == TODAY
    assert lr.failed_step is None and lr.run_id == "20261207T100000-mac-mini-seongmin"
    assert local_get(env.cfg, "done", env.home) == TODAY and not env.lock_exists()
    assert not (env.brain / "reports" / f"{TODAY}.md").exists() and env.messages() == []
    log = env.log_text()
    for name, _ in routine.STEPS:
        assert f"단계 {name}" in log
    assert "단계 extract: skipped 아직 없음" in log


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
    assert data["message_ref"] == "file-1"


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
    assert r.status == "failed" and r.reason.startswith("fetch") and steps_mod.calls == []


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
    for rel in ("base/a 2.md", "inbox/x 2.jsonl", "base/Conflict_b.md", "reports/2026-12-07.md", "base/a2.md",
                "base/note (2).md", "archive/z 2.md"):
        (brain / rel).parent.mkdir(parents=True, exist_ok=True)
        (brain / rel).write_text("x")
    assert find_conflicts(brain) == ["base/Conflict_b.md", "base/a 2.md", "inbox/x 2.jsonl"]


def test_conflicts_step_notes_report(env):
    (env.brain / "base" / "a 2.md").write_text("x")
    lines = []

    class Ctx:
        cfg = env.cfg
        log = staticmethod(lines.append)

        class report:
            notes = []

            @classmethod
            def note(cls, text):
                cls.notes.append(text)
    r = check_conflicts(Ctx)
    assert r.counts == {"conflicts": 1} and "base/a 2.md" in r.message
    assert Ctx.report.notes == ["충돌 사본 1개: base/a 2.md"] and lines == ["충돌 사본: base/a 2.md"]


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
    assert any(l.startswith("OK 접근 판정: 업로드됨") for l in lines)
    assert any(l.startswith("OK claude -p: '# 장기기억'") for l in lines)
    assert all(l.startswith(("OK ", "FAIL ")) for l in lines)
    env.access_result = Access(False, "앞 probe 없음")
    env.ping_error = LlmError("401")
    lines = routine.doctor(env.cfg, NOW, sb_home=env.home, access=env.access, ping=env.ping, run=fake_run)
    assert "FAIL 접근 판정: 앞 probe 없음 (지금 칸 -)" in lines and "FAIL claude -p: 401" in lines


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
    line = routine._launchd_ping(cfg, run=fake_run, sleep=lambda _: None)
    assert line == "OK launchd claude -p: '# 장기기억' (3 turns, $0.01)"
    assert calls[0][:4] == ["launchctl", "submit", "-l", "dev.second-brain.personal.doctor"]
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
    line = routine._launchd_ping(cfg, run=fake_run, sleep=lambda _: None, monotonic=lambda: next(clock))
    assert line.startswith("FAIL launchd") and calls[-1][1] == "remove"
