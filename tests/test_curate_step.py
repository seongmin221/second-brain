"""가짜 claude로 루틴 한 번: 정리 단계 6–10을 실제 routine.run·llm.run_json·FileMessenger로 돈다 (2c Task 11).

공용 fake_claude.py는 응답 하나만 내므로, 프롬프트(stdin)를 보고 단계별 응답을 고르는 작은 대역을 임시로 만든다.
"""
from __future__ import annotations

import json
import sys

from curate_util import obs, put, session
from sb import llm
from sb.curate.indexes import INDEX_CHARS, INDEX_LINES, measure
from test_routine import TODAY, Env

BODY = "## 패턴\n- 작게 나눈다\n## Claude가 적용할 때\n- 작게 나눠 제안\n## 예외\n- 아직 없음\n"

FAKE = r'''
import json, os, sys
stdin = sys.stdin.read()
log = os.environ["FAKE_CURATE_LOG"]
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "env_sb_disable": os.environ.get("SB_DISABLE_HOOKS")}) + "\n")
answers = json.loads(open(os.environ["FAKE_CURATE_ANSWERS"], encoding="utf-8").read())
key = "patterns" if "패턴 갱신 단계" in stdin else "promote" if "장기 승급 단계" in stdin else "lint"
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 3, "usage": {},
                  "total_cost_usd": 0.01, "structured_output": answers[key]}))
'''


def test_routine_runs_curate_with_fake_claude(tmp_path, monkeypatch):
    env = Env(tmp_path)
    cfg = env.cfg
    (cfg.brain_root / "usage").mkdir()
    for sid in ("s1", "s2", "s3"):
        session(cfg, sid)
    ev = [obs(cfg, f"관찰 {i}", sessions=[f"s{i}"], weight=2, age=4, note_id=f"20261101-o{i}") for i in (1, 2, 3)]
    put(cfg, "base", "옛 교훈", "lesson", note_id="20261101-old", age=200)
    put(cfg, "important", "안 쓰는 장기", "lesson", note_id="20261101-unu", age=200)
    cand = put(cfg, "base", "자주 쓰는 교훈", "lesson", note_id="20261101-cand", age=30)
    with open(cfg.brain_root / "usage" / "personal-mac-mini-seongmin.jsonl", "w", encoding="utf-8") as f:
        f.write(json.dumps({"ts": f"{TODAY}T08:00:00+09:00", "id": cand, "event": "marked"}) + "\n")
    put(cfg, "base", "git rebase 방법", "howto", note_id="20261101-g1", age=30, tags=["git"])
    put(cfg, "base", "rebase 하는 법", "howto", note_id="20261101-g2", age=30, tags=["git"])
    answers = {
        "patterns": {"new": [{"title": "작게 나누기", "summary": "작게 나눈다", "kind": "작업 방식", "body": BODY,
                              "evidence": ev, "tags": ["방식"], "reason": "세 세션에서 작게 나눔"}], "updates": []},
        "promote": {"decisions": [{"id": cand, "promote": True, "reason": "여러 작업에서 씀"}]},
        "lint": {"merges": [{"keep": "20261101-g1", "drop": "20261101-g2", "summary": "rebase 방법",
                             "body": "합친 본문\n", "reason": "같은 방법"}], "contradictions": [], "tag_merges": [],
                 "link_fixes": []},
    }
    ans_path, log = tmp_path / "answers.json", tmp_path / "fake-log.jsonl"
    ans_path.write_text(json.dumps(answers, ensure_ascii=False), encoding="utf-8")
    script = tmp_path / "fake_curate.py"
    script.write_text(FAKE, encoding="utf-8")
    wrapper = tmp_path / "claude"
    wrapper.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{script}' \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("SB_CLAUDE_BIN", str(wrapper))
    monkeypatch.setenv("FAKE_CURATE_LOG", str(log))
    monkeypatch.setenv("FAKE_CURATE_ANSWERS", str(ans_path))
    monkeypatch.setattr(llm, "RUN_DIR", tmp_path / "sbh" / "run")

    steps = (("patterns", "sb.curate:update_patterns"), ("usage_archive", "sb.curate:usage_and_archive"),
             ("promote", "sb.curate:promote"), ("indexes", "sb.curate:rebuild_indexes"), ("lint", "sb.curate:lint"))
    r = env.run(steps=steps)
    assert r.status == "ran", env.log_text()

    report = (env.brain / "reports" / f"{TODAY}.md").read_text(encoding="utf-8")
    assert "## 장기기억 승급" in report and "[[자주 쓰는 교훈]] — 여러 작업에서 씀" in report
    assert "### 패턴" in report and "[[작게 나누기]] — 세 세션에서 작게 나눔" in report
    assert "## 정리 (lint·보관)" in report and "[[옛 교훈]] — 보관:" in report
    assert "[[rebase 하는 법]] — 보관: " in report and "[[git rebase 방법]] — " in report
    asks = [m for m in env.messages() if m.get("op") == "ask"]
    assert [(m["question"]["kind"], m["question"]["payload"]["note_id"]) for m in asks] == \
        [("demote", "20261101-unu")]
    index = (env.brain / "important" / "index.md").read_text(encoding="utf-8")
    lines, chars = measure(index)
    assert "[[자주 쓰는 교훈]]" in index and lines <= INDEX_LINES and chars <= INDEX_CHARS
    assert json.loads((env.brain / "state" / "last-lint.json").read_text())["date"] == TODAY
    from sb.state import read_last_run
    assert read_last_run(cfg).status == "ok"
    calls = [json.loads(l) for l in log.read_text().splitlines()]
    assert len(calls) == 3
    for got in calls:
        argv = got["argv"]
        assert "--json-schema" in argv and argv[argv.index("--allowedTools") + 1] == "Read,Grep,Glob"
        assert got["env_sb_disable"] == "1"
    text = env.log_text()
    for name, _ in steps:
        assert f"단계 {name}: ok" in text
    assert "세 세션에서 작게 나눔" not in text   # 로그에는 노트 내용이 없다 (D25)
