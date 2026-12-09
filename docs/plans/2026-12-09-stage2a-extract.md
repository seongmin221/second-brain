# Second Brain 2a(추출) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task (Native, 한 세션). Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 루틴 단계 4·5(`sb.extract:extract`, `sb.extract:close_sessions`)를 채운다.
- 수집함(`inbox/<session_id>.jsonl`)의 새 줄을 표시한 지점부터 읽어 `claude -p` 판단(JSON op)을 받는다.
- `NoteStore`로 단기기억 노트(관찰·교정·기각·일반 노트·작업 일지)를 만들거나 고친다.
- `applied`·`marked` 이벤트를 usage에 남기고, 보고에 올리고, 표시를 옮긴다.
- 완료되고 끝까지 추출된 수집함 파일을 `archive/inbox/`로 옮긴다.
- **어느 지점에서 끊겨도 다시 돌리면 같은 결과다(D1).** 중복 노트가 생기지 않는다.

프롬프트의 판단 기준은 데이터가 쌓인 뒤 맞춘다. 2a는 뼈대, 프롬프트 초안, 가짜 LLM 응답 테스트까지 한다.

**Architecture:** `src/sb/extract/` 패키지 안에서 끝낸다. 진입점 `extract`·`close_sessions`는 이름을 유지한다.
- 한 번의 LLM 호출 단위를 **묶음**이라 한다. 묶음은 여러 세션의 새 줄 구간(segment)을, 렌더한 프롬프트 전체가 상한을 넘지 않을 만큼 모은 것이다(리뷰 1-3).
- 묶음마다 **판단을 먼저 저장하고(write-ahead) 저장한 판단을 적용한다.**
  1. LLM 판단을 받는다(아무것도 쓰지 않음).
  2. 판단을 `state/extract/marks.json`의 `pending`에 적는다. 이때 새 노트 id를 미리 정해 함께 적는다.
  3. 노트를 만들거나 고친다.
  4. usage 이벤트를 덧붙인다.
  5. 보고 항목을 더하고 보고 JSON을 저장한다.
  6. 표시를 옮기면서 `pending`을 지운다(한 번의 원자적 쓰기).
- 끊긴 뒤 다음 실행은 `pending`이 남아 있으면 LLM을 다시 부르지 않고 저장된 판단을 다시 적용한다. 각 op는 "이미 됐는지"를 파일로 판정할 수 있게 만든다(아래 "다시 적용 규칙").

**Tech Stack:** Python 3.9 표준 라이브러리. 테스트는 pytest(`.venv/bin/python -m pytest -W error::ResourceWarning`, `docs/notes/routine-probe.md` "테스트 환경 메모"). LLM은 2-0의 `ctx.llm`(= `llm.run_json`, sonnet, 읽기 도구만).

**Spec:**
- 설계 문서 "추출: 수집함 → 단기기억", "나에 대한 지식", "작업 일지", "사용 기록", "노트 스키마", "중앙 루틴 단계" 4·5, "공통 규칙"
- 의사결정 D34, D42, D68–D71, D76, D79, D80, D86
- 2-0 계획서 `docs/plans/2026-12-07-stage2-base.md`의 "2a·2b·2c 개요", "트랙별 담당 파일", Global Constraints
- `docs/notes/stage2-base-carryover.md` (important 2건, ApplyAborted 계약, "끊겨도 같은 결과")

## Global Constraints

- 2-0 Global Constraints 전부(3.9 표준 라이브러리, `from __future__ import annotations`, 파일 쓰기는 `sb.fsio`로만, 노트 변경은 `NoteStore`로만, LLM은 판단만).
- 2a가 쓰는 곳은 다음뿐이다.
  - 노트: `ctx.store`(`NoteStore`) 메서드
  - `state/extract/marks.json`: `sb.state.write_json`
  - `usage/<purpose>-<device>.jsonl`: `sb.fsio.append_jsonl`(1단계 형식 `{"ts","id","event"}`)
  - 보고: `ctx.report.add`·`save`
  - `inbox/` → `archive/inbox/`: `sb.fsio.move`(수집함 파일은 노트가 아니다)
- 2a는 `state/excluded.jsonl`(2b)을 직접 해석하지 않는다. 2b 계획서(`feature/stage2b-slack`, 커밋 77d385e)가 정한 `sb.exclude.active_exclusions(cfg) -> list[dict]`로만 읽는다(아래 "2b 의존").
- 실행 로그에는 노트 id·상대 경로·세션 id·줄 번호·건수만 남긴다. 수집함 글과 노트 내용은 남기지 않는다 (D25, D49).
- 숫자 시작값(운영하며 조정, D9):
  - 프롬프트 전체(지시문·제외 예시·맥락·새 줄) 상한 `PROMPT_CHARS = 80_000`. 조각 상한(맥락 `CONTEXT_CHARS`, 줄 하나 `LINE_CHARS = 20_000`, 제외 항목 하나 `EXCLUSION_CHARS = 500`, 끝난 앞부분 파일 목록 5개)의 최악 합이 이 안에 들어와, 어떤 세션도 혼자 상한을 넘지 않는다(리뷰 1-3)
  - 세션 앞부분 맥락 `CONTEXT_CHARS = 15_000`(세션마다, 끝에서부터)
  - 한 실행의 LLM 호출 상한 `MAX_CALLS = 20`. 남은 줄은 다음 날 이어서 하고, 보고에 "남은 수집함 n세션"을 적는다(첫 실행에 쌓인 수집함이 한꺼번에 돌지 않게).
  - 제외 예시 `EXCLUDED_EXAMPLES = 20`(최근 줄)
  - 세션 완료 무기록 `COMPLETE_DAYS = 30`
  - LLM: `llm.DEFAULT_MODEL`(sonnet), `DEFAULT_MAX_TURNS`(30), `DEFAULT_TIMEOUT`(900초)

## Review Focus

실제로 일어나는 경우 위주다.

1. **끊긴 뒤 다시 돌기(D1).** 로그아웃·종료·`kill`로 단계 중간에 끊긴 뒤 다음 깨우기가 다시 돈다. → 최종 노트·고치기 전 내용·usage·보고·표시가 한 번에 돈 것과 같다. 중복 노트가 없다. Task 8의 표 테스트가 모든 쓰기 지점에서 고정한다.
2. **LLM이 틀린 판단을 줌.** 없는 노트 id, 같은 노트를 두 번 고침, 묶음 밖 줄 번호, 형식이 틀린 op. → 그 op·이벤트만 거부하고 로그·보고에 건수를 남긴다. 나머지는 적용한다. Task 4·5가 고정한다.
3. **다른 기기가 수집함에 쓰는 중.** 마지막 줄이 줄바꿈 없이 끝남, JSON이 깨진 줄. → 줄바꿈으로 끝난 줄까지만 읽는다. 깨진 줄은 건너뛰되 줄 수에는 넣어 표시가 막히지 않는다. Task 2가 고정한다.
4. **완료 세션을 옮긴 뒤 같은 세션 id로 새 파일이 생김(resume).** → 새 파일은 처음부터 추출하고, `archive/inbox/`의 앞부분을 맥락으로 준다. 옛 표시를 새 파일에 쓰지 않는다(첫 줄 지문). Task 2·7이 고정한다.
5. **디스크·드라이브 쓰기 실패(`ApplyAborted`).** → 이미 적용한 것은 보고에 올리고 단계를 실패로 만든다. 다음 실행이 `pending`에서 이어서 한다. Task 6이 고정한다.
6. **작업 일지 이름.** 다른 기기의 세션(예: 그 기기의 herdr worktree)에서 온 줄도 hook이 쓰는 작업 일지와 같은 `projects/<이름>.md`로 간다. 결정 2에 따른다.

---

## File Structure

```
src/sb/extract/__init__.py   # 진입점 extract(ctx), close_sessions(ctx) (수정, stub 채움)
src/sb/extract/sessions.py   # 새: 수집함 읽기(완전한 줄, 첫 줄 지문, 완료 판정), marks.json 읽기·쓰기
src/sb/extract/prompt.py     # 새: 묶음 만들기, 프롬프트 글, 응답 스키마, 응답 검사(op 접기, 이벤트)
src/sb/extract/journal.py    # 새: pending 적기와 다시 적용 규칙(멱등 적용)
src/sb/prompts/extract.md    # 새: 추출 프롬프트 초안 (판단 기준은 데이터가 쌓인 뒤)
tests/test_extract_sessions.py, test_extract_prompt.py, test_extract_journal.py,
tests/test_extract_step.py, test_extract_crash.py
```

공통 파일 변경(승인 필요, 아래 "공통 파일 변경"):
```
src/sb/conflicts.py          # important 1: WORKS 사본도 UNKNOWN
src/sb/notes.py              # important 2, nit 5(sanitize_title 멱등), reserve_id·create(note_id)
src/sb/report.py             # save(): 번호 없이 저장
src/sb/hooks.py              # (결정 2) 수집함 항목에 project
tests/test_conflicts.py(새) 또는 test_notes.py, test_report.py, test_hooks.py
```

### brain 저장소 안 새 경로 (설계 "폴더와 파일 이름" 중 2a 몫)

| 경로 | 형식 | 쓰는 것 |
| --- | --- | --- |
| `state/extract/marks.json` | 아래 | 추출 단계·세션 정리 단계 |
| `archive/inbox/<sid>.jsonl` | 수집함 파일 그대로 | 세션 정리. 같은 이름이 있으면 `<sid>.2.jsonl`, `<sid>.3.jsonl`… (세션 id에 `.`이 없어 겹치지 않음) |

```json
{"v": 1,
 "sessions": {"<sid>": {"line": 42, "head": "<첫 줄 sha256 앞 16자>", "updated": "<ISO>"}},
 "pending": null}
```

- `line`: 이 파일에서 추출을 마친 완전한 줄 수. 다음 추출은 `line`번째 줄(0부터)부터다.
- `head`: 그 파일 첫 줄의 지문. 지금 파일의 첫 줄 지문과 다르면 다른 파일(옮긴 뒤 새로 생긴 같은 세션 id)로 보고 표시를 0으로 본다.
- `pending`: 저장했지만 아직 다 적용하지 않은 판단. 없으면 `null`.

```json
{"run_id": "…", "saved_at": "…",
 "segments": [{"sid": "…", "head": "…", "from": 42, "to": 97}],
 "ops": [{"op": "create", …}, {"op": "update", …}],
 "ids": ["20261209-ab12", null],
 "before": [null, "<고치기 전 노트 파일 sha256>"],
 "events": [{"ts": "<근거 줄의 ts>", "id": "<노트 id>", "event": "applied"}],
 "errors": ["3: 없는 노트 id: …"]}
```

- `ops`는 LLM 응답을 검사·접은 뒤의 op다(Task 4). `ids[i]`는 create op에 미리 정한 새 노트 id, `before[i]`는 update op 대상 노트의 그때 파일 해시다.
- `events`는 usage에 덧붙일 줄 그대로다. `ts`는 실행 시각이 아니라 **근거 줄의 `ts`**라서, 다시 적용해도 같은 줄이 된다.

---

## 다시 적용 규칙 (D1의 중심)

`pending`을 적용하는 함수는 처음 적용과 다시 적용이 같다. op마다 이미 됐는지 파일로 판정한다.

| op | 이미 됐는가 | 됐으면 | 아니면 |
| --- | --- | --- | --- |
| create | `ids[i]`가 `store.ids`에 있다 | 그 노트로 `Applied("create", …)`를 만든다(쓰지 않음) | `store.create(op, note_id=ids[i])` |
| update | 대상 노트 파일 해시가 `before[i]`와 다르다 | `archive/versions/<id>/`에서 `content` 해시가 `before[i]`인 사본(이름순 마지막)을 찾아 `Applied("update", …, version=그 사본)`을 만든다. 못 찾으면 version 없이 만들고 로그에 남긴다 | `store.update(op)` |
| 오류였던 op | 다시 검사하면 같은 `OpError`다 | errors에 남긴다 | – |

- 한 묶음에서 같은 노트를 고치는 update가 여럿이면 저장하기 전에 하나로 접는다(meta는 차례로 합치고, body는 마지막 non-null, reason은 ` / `로 잇는다). 그래야 `before`가 하나로 정해진다.
- usage 줄은 다시 덧붙여도 내용이 같다. 2c는 usage를 합칠 때 같은 줄(`ts`·`id`·`event`가 같음)을 한 번으로 센다(결정 3, 2c에 넘기는 계약).
- 보고 항목은 `(stage, action, note_id, path, version)`이 같은 항목이 `ctx.report.items`에 이미 있으면 더하지 않는다.
- 표시를 옮기는 쓰기와 `pending`을 지우는 쓰기는 같은 파일 한 번의 원자적 쓰기다. 그래서 "표시는 옮겼는데 판단이 남음"이나 그 반대 상태는 없다.

끊긴 지점별 결과:

| 끊긴 곳 | 다음 실행 |
| --- | --- |
| LLM 호출 중·`pending` 쓰기 전 | 남은 것 없음. 같은 줄로 LLM을 다시 부른다 |
| `pending`을 쓴 뒤 ~ 노트 쓰기 중간 | `pending`을 다시 적용한다. 이미 만든 노트는 건너뛰고(미리 정한 id), 이미 고친 노트는 고치기 전 사본을 찾아 보고에 잇는다 |
| update의 고치기 전 사본만 쓰고 노트는 아직 | 해시가 그대로라 다시 고친다. 같은 내용의 사본이 하나 더 남는다(해 없음, 되돌리기 결과 같음) |
| usage 덧붙이기 뒤 | 같은 줄이 다시 덧붙는다. 2c가 한 번으로 센다 |
| 보고 저장 뒤 ~ 표시 쓰기 전 | 보고 항목은 이미 있어 더하지 않는다 |
| 표시 쓰기 뒤 | 그 묶음은 끝났다. 다음 묶음부터 |
| 세션 정리: 옮긴 뒤 ~ 표시 지우기 전 | 다음 세션 정리가 `archive/inbox/`에서 같은 첫 줄 지문의 파일을 보고 그 표시를 지운다. 그 사이 같은 id로 새 파일이 생겨도 지문이 달라 0부터 읽는다 |

받아들이는 한계(드묾, 근거와 함께):
- 끊긴 실행과 다시 도는 실행이 **자정을 넘으면**, 끊긴 실행이 저장한 보고 항목은 전날 보고 JSON에 남고 보내지지 않는다. 노트는 남아 있고 `archive/versions/`로 되돌릴 수 있다. 다시 도는 실행이 다시 적용한 op는 오늘 보고에 들어간다.
- `ApplyAborted`로 실패한 날 보고에 올린 항목은, 다음 날 다시 적용하면 다음 날 보고에도 다시 나온다(제외해도 같은 노트를 같은 방식으로 되돌린다).
- `pending`을 쓴 뒤 다시 적용하기 전에 사람이 그 노트를 Obsidian에서 고치면 update를 "됐음"으로 본다. 로그에 남긴다.

---

## 공통 파일 변경 (계획 승인 때 함께 승인, 승인되면 이 브랜치에서 고침)

| 파일 | 무엇을 | 왜 |
| --- | --- | --- |
| `conflicts.py` | carryover important 1: WORKS 사본(`Conflict_…`)은 같은 폴더에 읽지 못한 노트가 있으면 UNKNOWN | 2a의 update가 사본을 고치는 것을 막는다 |
| `notes.py` | carryover important 2: create의 meta에 값이 None인 `type`·`summary`는 거부하지 않고 버린다 | LLM이 meta에 `"summary": null`을 넣으면 op 전체가 거부된다 |
| `notes.py` | carryover nit 5: `sanitize_title`을 두 번 적용해도 같게(멱등) | 작업 일지를 만드는 쪽(2a)과 읽는 쪽(hook)의 경로가 갈린다 |
| `notes.py` | `NoteStore.reserve_id()`, `create(op, note_id=None)` | 새 노트 id를 판단 저장 때 미리 정해 다시 적용을 멱등으로(D1) |
| `report.py` | `Report.save()`: 번호를 매기지 않고 `state/reports/<date>.json`에 저장 | 끊기면 그 실행의 보고 항목을 잃는다. 묶음마다 저장한다(D1) |
| `__init__.py` | (2a에서는 하지 않음) | `state/extract/` 새 형식이라 minor를 올려야 하지만, 매니저가 병합 때 main에서 올린다(결정 5) |
| `hooks.py` | 수집함 항목에 `project`(= `project_name(cwd)`)를 더한다(결정 2) | 다른 기기의 작업 폴더는 추출하는 기기에 없어 이름을 바르게 계산할 수 없다 |

## carryover nit 처리

| nit | 처리 | 이유 |
| --- | --- | --- |
| 3 `routine.py:155` frontmatter 없는 `.md` 사본이 "의심" | 받지 않음 | 2a 경로가 아님(보고 문구). 충돌 사본을 다루는 2c lint가 받는다 |
| 4 `drive.py:146` probe-judged 쓰기 실패 | 받지 않음 | 2a 경로가 아님 |
| 5 `notes.py:213` `project_log_path` 두 번 정리 | **받음**(Task 1) | 2a가 작업 일지를 만드는 바로 그 경로다. 원인인 `sanitize_title`을 멱등으로 고친다 |
| 6 `notes.py:106` UNKNOWN id가 duplicates에 섞임 | 받지 않음 | 원본 frontmatter가 깨진 동안만 생기고, `problems`에는 이미 바른 문구("원본을 읽지 못해…")가 남는다. 틀린 것은 op 오류 문구뿐이다. 사람이 원본을 고치면 풀린다 |
| 7 `routine.py:617` 실패 알림이 늦음 | 받지 않음 | 2a 경로가 아님 |

## ApplyAborted 계약

2a는 `store.apply` 대신 op를 하나씩 적용한다(다시 적용 규칙 때문). 같은 계약을 지킨다.
- op의 `OpError`는 `"<번호>: <이유>"`로 남기고 계속한다.
- 쓰기 `OSError`가 나면 남은 op를 하지 않고 `notes.ApplyAborted(applied, errors)`를 낸다.
- `extract`는 이를 받아 `e.applied`를 보고에 더하고 `report.save()`한 뒤 다시 낸다. 루틴이 단계를 실패로 만든다.
- `pending`은 지우지 않는다. 다음 실행(다음 날 또는 `--force`)이 다시 적용 규칙으로 이어서 한다.

---

### Task 1: carryover important 2건과 nit 5 (공통 파일)

**Files:**
- Modify: `src/sb/conflicts.py`, `src/sb/notes.py`
- Test: `tests/test_notes.py`(기존), 판정 표는 `tests/test_conflicts.py`(새)

**important 1 — 원인:** `judge`가 "원본을 읽지 못했는가"를 원본 이름을 알 때만 본다. WORKS 사본은 원본 이름을 모르므로 늘 "읽지 못한 원본 없음"으로 판정된다.
- 고침: 사본 모양 파일의 **원본 후보**를 정한다. iCloud는 `original_name` 하나, WORKS는 같은 폴더의 다른 `.md` 전부다. 후보 중 하나라도 `unreadable`이면 UNKNOWN이다.
- 같은 원인의 다른 곳: `find_conflicts`(판정을 그대로 씀 → UNKNOWN은 "의심"으로 보고, 바뀌지 않음), `_free_name`(사본 모양 이름을 만들지 않음, 관계없음).
- 불변식: **원본 후보를 하나라도 읽지 못하면, id가 고유해 보여도 사본은 정본이 되지 않는다.**

**important 2 — 원인:** `_create_fields`가 `k in op.meta`로 키만 보고, `{**op.meta}`가 최상위 값을 None으로 덮는다.
- 고침: meta에서 값이 None인 `type`·`summary`는 버린다. 값이 있으면 지금처럼 거부한다("최상위에 둔다").
- 같은 원인의 다른 곳: meta의 `project`는 이미 `op.meta.get("project") not in (None, op.project)`로 본다. `_check_fields`는 None을 "값 없음"으로 다룬다. 둘 다 그대로.
- 불변식: **meta의 None은 "값 없음"이라 최상위 값을 덮지 않고, 그 자체로 op를 거부하지 않는다.**

**nit 5 — 원인:** `sanitize_title`이 `strip(".")`와 `strip()`을 한 번씩만 해서 `". . x"` 같은 이름은 두 번째 적용에서 또 바뀐다.
- 고침: 앞뒤를 `strip(" .")`로 다듬고, 자른 뒤 `rstrip(" .")`. 두 번 적용해도 같다.
- 같은 원인의 다른 곳: `project_log_path`(create는 정리한 이름, hook은 원래 이름을 넘김), `_missing`(검사만). 멱등이면 모두 같은 결과다.
- 불변식: **`sanitize_title(sanitize_title(x)) == sanitize_title(x)`, 그래서 `project_log_path(root, x) == project_log_path(root, sanitize_title(x))`.**

- [ ] **Step 1: 실패하는 표 테스트**

```python
@pytest.mark.parametrize("files,ids,unreadable,expected", [
    # iCloud: 원본을 읽지 못함 → UNKNOWN, 읽음·id 다름 → SUSPECT, id 같음 → COPY
    (["b.md", "b 2.md"], {"b 2.md": "X"}, ["b.md"], {"b 2.md": UNKNOWN}),
    (["b.md", "b 2.md"], {"b.md": "Y", "b 2.md": "X"}, [], {"b 2.md": SUSPECT}),
    (["b.md", "b 2.md"], {"b.md": "X", "b 2.md": "X"}, [], {"b 2.md": COPY}),
    # WORKS: 같은 폴더에 읽지 못한 노트 → UNKNOWN (carryover 재현), 다른 폴더면 SUSPECT
    (["base/b.md", "base/Conflict_b.md"], {"base/Conflict_b.md": "X"}, ["base/b.md"], {"base/Conflict_b.md": UNKNOWN}),
    (["base/Conflict_b.md", "projects/x.md"], {"base/Conflict_b.md": "X"}, ["projects/x.md"], {"base/Conflict_b.md": SUSPECT}),
    (["base/b.md", "base/Conflict_b.md"], {"base/b.md": "X", "base/Conflict_b.md": "X"}, [], {"base/Conflict_b.md": COPY}),
])
def test_judge_table(...)
def test_scan_works_copy_not_canonical_when_original_unreadable(tmp_path):
    # base/b.md(id X, frontmatter 깨짐) + base/Conflict_b.md(id X) → X는 ids에 없고 duplicates에 있음, update는 OpError

@pytest.mark.parametrize("meta,ok", [
    ({"summary": None}, True), ({"type": None}, True), ({"summary": None, "type": None, "tags": None}, True),
    ({"summary": "다른 요약"}, False), ({"type": "fact"}, False)])
def test_create_meta_none_does_not_override(store, meta, ok)   # ok면 최종 summary·type은 최상위 값

@pytest.mark.parametrize("name", [". . x", "x .", "  .a. ", "a" * 79 + ". b", "Conflict_a", "../a/b"])
def test_sanitize_title_idempotent(name)                      # 두 번 == 한 번
def test_project_log_path_same_for_raw_and_sanitized(tmp_path) # 위 이름들로 create한 일지 경로 == hook이 계산한 경로
```

- [ ] **Step 2: 실패 확인** — Run: `.venv/bin/python -m pytest tests/test_conflicts.py tests/test_notes.py -q -W error::ResourceWarning` / Expected: 새 테스트 실패
- [ ] **Step 3: 구현** — `conflicts.judge`, `notes._create_fields`, `notes.sanitize_title`
- [ ] **Step 4: 통과 확인** — 전체 `pytest` / Expected: all passed
- [ ] **Step 5: Commit** — `fix: WORKS 충돌 사본 판정, create meta의 빈 값, 제목 정리 멱등 (2-0 carryover)`

---

### Task 2: 2a가 쓰는 공통 인터페이스 (공통 파일)

**Files:**
- Modify: `src/sb/notes.py`, `src/sb/report.py`, `src/sb/hooks.py`(결정 2)
- Test: `tests/test_notes.py`, `tests/test_report.py`, `tests/test_hooks.py`

**Interfaces (Produces):**
- `NoteStore.reserve_id(self) -> str`: `_new_id`와 같은 규칙. `ids`·`duplicates`·이미 예약한 id와 겹치지 않는다. 파일을 쓰지 않는다.
- `NoteStore.create(self, op: CreateOp, note_id: Optional[str] = None) -> Applied`: `note_id`가 있으면 그 id로 만든다. `ids`·`duplicates`에 이미 있으면 `OpError`. 없으면 지금처럼 새로 뽑는다.
- `Report.save(self) -> None`: 번호를 매기지 않고 저장한다. 다시 읽으면 번호 없는 항목(`n == 0`)으로 돌아오고, `finalize`가 그때 번호를 매긴다(기존 동작).
- 수집함 항목에 `"project": project_name(cwd)`(None이면 키 없음). `make_entry`를 부르는 hook·`sb-note` 모두.

- [ ] **Step 1: 실패하는 테스트**

```python
def test_reserve_id_unique(store)              # 1000번 예약 → 모두 다르고 기존 id와 겹치지 않음
def test_create_with_note_id(store)            # note_id="20261209-zz01" → 그 id·파일, ids 갱신
def test_create_with_existing_id_rejected(store)  # 있는 id → OpError, 파일 변경 없음
def test_report_save_keeps_unnumbered(tmp_path)   # add → save → 새 Report로 읽음 → n == 0, finalize 뒤 번호
def test_report_save_then_other_stage_numbers_in_order(tmp_path)
    # 추출 항목 save → 같은 날 승급 항목 add → finalize: 승급이 앞 번호 (STAGES 순서 유지)
def test_entry_has_project(...)                # cwd가 git worktree면 저장소 이름, 홈이면 키 없음
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 전체 통과
- [ ] **Step 5: Commit** — `feat: 추출이 쓰는 노트 id 예약, 보고 중간 저장, 수집함 항목에 project`

---

### Task 3: 수집함 읽기와 표시

**Files:**
- Create: `src/sb/extract/sessions.py`
- Test: `tests/test_extract_sessions.py`

**Interfaces (Produces):**
- `@dataclass Line: n: int; raw: str; entry: Optional[dict]` (`entry`가 None이면 깨진 줄)
- `@dataclass Session: sid: str; path: Path; lines: List[Line]; head: Optional[str]; partial: bool`
  - `lines`는 줄바꿈으로 끝난 줄만. `partial`은 마지막에 줄바꿈 없는 조각이 있었는지.
  - `head`는 첫 줄의 `sha256(raw)[:16]`, 줄이 없으면 None.
- `read_session(path: Path) -> Session`: 파일 이름에서 sid(`valid_session_id`가 아니면 건너뜀).
- `list_sessions(brain_root: Path) -> List[Path]`: `inbox/*.jsonl`(숨김 제외), 이름순.
- `archived_paths(brain_root: Path, sid: str) -> List[Path]`: `archive/inbox/<sid>.jsonl`, `<sid>.<n>.jsonl`(n 순).
- `is_complete(s: Session, now: datetime) -> bool`: `kind == "note" and note_kind == "end"` 줄이 있거나, 마지막 줄의 `ts`가 `COMPLETE_DAYS`일보다 오래됨(`ts`를 읽지 못하면 파일 mtime).
- `@dataclass Marks: sessions: Dict[str, dict]; pending: Optional[dict]`
- `read_marks(cfg) -> Marks`: 없으면 빈 것. 깨졌으면 `StateError`(추측하지 않음, 단계 실패).
- `write_marks(cfg, marks: Marks) -> None`: `state.write_json`.
- `start_line(marks: Marks, s: Session) -> int`: 표시의 `head`가 `s.head`와 같으면 `line`, 아니면 0.

- [ ] **Step 1: 실패하는 테스트**

```python
def test_reads_only_complete_lines(tmp_path)     # 마지막 줄이 줄바꿈 없음 → lines에서 빠지고 partial True
def test_broken_json_line_counted(tmp_path)      # 깨진 줄 → entry None, n은 이어짐
def test_head_changes_resets_start(tmp_path)     # 표시 head와 다른 파일 → start_line 0
@pytest.mark.parametrize("lines,days_ago,expected", [
    ([{"kind": "note", "note_kind": "end"}], 0, True),
    ([{"kind": "user"}], 31, True), ([{"kind": "user"}], 29, False),
    ([{"kind": "note", "note_kind": "decision"}], 1, False)])
def test_is_complete(...)
def test_marks_roundtrip_and_broken(tmp_path)    # 없음 → 빈 Marks, 깨짐 → StateError
def test_archived_paths_order(tmp_path)          # <sid>.jsonl, <sid>.2.jsonl, <sid>.10.jsonl 순
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 추출 표시와 수집함 읽기`

---

### Task 4: 묶음, 프롬프트, 응답 검사

**Files:**
- Create: `src/sb/extract/prompt.py`, `src/sb/prompts/extract.md`
- Test: `tests/test_extract_prompt.py`

**묶음:** 세션 이름순으로, 각 세션의 `start_line`부터 끝까지를 구간(segment)으로 만든다. 크기는 실제로 보낼 글로 잰다: 고정 부분(지시문·제외 예시) + 구간마다 머리·맥락·새 줄. `build_prompt` 길이가 `PROMPT_CHARS`를 넘기 전까지 한 묶음에 담고, 한 세션이 크면 줄 단위로 나눈다. 줄 하나가 `LINE_CHARS`를 넘으면 뒷부분을 생략하고 파일을 Read로 보게 한다. 새로 제외된 항목은 세션 줄과 섞지 않고 따로 묶는다(리뷰 1-1·3).

**프롬프트 글** (`extract.md` 틀에 채움):
- 규칙: 설계 "추출 기준" 표, D34(같은 내용의 노트가 있으면 update), 작업 일지 규칙("현재 상태"는 고쳐 쓰고, 일지는 날짜 아래 3–5줄 덧붙이며, update의 body는 **전체 본문**이므로 먼저 Read), 관찰의 weight 기준, 다른 에이전트(`kind: agent`) 글은 사용자 결정이 아님, 같은 sb-note 메모가 여러 번이면 한 노트로.
- 찾는 법: brain 경로, `base/index.md`·`important/index.md`, `projects/<이름>.md`, Grep으로 keywords. 노트 id는 frontmatter의 `id`.
- 사용자가 뺀 것: `exclusions(cfg)`(아래 "2b 의존")의 최근 `EXCLUDED_EXAMPLES`개에서 `stage`·`action`·`title`·`type`·`reason`만 보여 준다.
- 세션마다: 세션 번호·sid·기기·프로젝트 이름(결정 2, 항목의 `project`, 없으면 `project_name(cwd)`), 맥락(앞부분 끝 `CONTEXT_CHARS`자, `archive/inbox/` 같은 세션 경로는 Read로 볼 수 있다고 알림), 새 줄. 새 줄은 `[<세션 번호>.<줄 번호>] <ts> <종류>: <글>`이다. qa는 질문 → 답.
- 판단 기준 문구는 초안이다. 데이터가 쌓인 뒤 맞춘다.

**응답 스키마:**
```python
RESPONSE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["ops", "applied"],
  "properties": {
    "ops": {"type": "array", "items": OP_SCHEMA},
    "applied": {"type": "array", "items": {"type": "object", "additionalProperties": False,
        "required": ["note_id", "ref"], "properties": {"note_id": {"type": "string"},
        "ref": {"type": "string", "description": "근거 줄 번호, 예: 2.15"}}}}}}
```
- `marked`는 LLM에게 묻지 않는다. `sb-note mark --note <id>` 줄(`kind: note`, `note_kind: mark`, `note_id`)을 스크립트가 그대로 이벤트로 바꾼다(D79: 규칙으로 되는 것은 스크립트).

**응답 검사** `prepare(data: dict, chunk, store) -> Prepared(ops, events, errors)`:
- `ops`: `parse_op`가 거부한 것은 errors에 남기고 뺀다. 같은 노트를 고치는 update는 하나로 접는다. observation create의 `sessions`는 LLM이 준 그대로 둔다. 없으면 추측해 채우지 않고 적용하되 warnings(거부가 아님)에 남긴다(리뷰 1-1·4).
- `applied`: `ref`가 묶음의 새 줄이 아니거나 `note_id`가 `store.ids`에 없으면 errors. 맞으면 `{"ts": 그 줄의 ts, "id", "event": "applied"}`.
- `marked`: 새 줄 중 mark 메모마다 `{"ts", "id": note_id, "event": "marked"}`. 없는 id면 errors.
- 같은 이벤트 줄은 한 번만.

- [ ] **Step 1: 실패하는 테스트**

```python
def test_chunks_respect_budget(tmp_path)         # 세 세션, 예산 작게 → 묶음 경계와 구간 from/to
def test_big_session_split_by_lines(tmp_path)
def test_prompt_contains_numbered_lines_and_context(tmp_path)   # "[1.42]", 맥락은 앞부분 끝, 제외 예시 20줄
def test_prompt_marks_agent_lines(tmp_path)      # kind agent → "다른 에이전트" 표시
def test_schema_is_json_and_embeds_op_schema()
@pytest.mark.parametrize("data,errors", [
    ({"ops": [{"op": "delete"}], "applied": []}, 1),                      # 모르는 op
    ({"ops": [], "applied": [{"note_id": "없음", "ref": "1.1"}]}, 1),       # 없는 노트
    ({"ops": [], "applied": [{"note_id": KNOWN, "ref": "9.9"}]}, 1),        # 묶음 밖 줄
])
def test_prepare_rejects_only_bad(data, errors)
def test_prepare_folds_updates_same_note()       # 두 update → 하나, meta 합침, 마지막 body, reason 이음
def test_marked_from_note_lines()                # mark 메모 → marked 이벤트, ts는 그 줄의 ts
def test_observation_sessions_never_guessed()   # 묶음 모양 × sessions 있음/없음 표
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 추출 묶음·프롬프트·응답 검사`

---

### Task 5: 판단 저장과 다시 적용

**Files:**
- Create: `src/sb/extract/journal.py`
- Test: `tests/test_extract_journal.py`

**Interfaces (Produces):**
- `make_pending(prepared, chunk, store, run_id, now) -> dict`: create마다 `store.reserve_id()`, update마다 대상 노트 파일의 `sha256`(읽지 못하면 None).
- `apply_pending(pending: dict, store: NoteStore) -> Tuple[List[Tuple[Applied, str]], List[str]]`: (Applied, reason) 목록과 errors. "다시 적용 규칙" 표대로 op마다 판정한다. 쓰기 `OSError`면 `ApplyAborted(applied, errors)`(applied는 Applied 목록).
- `find_version(store, note_id, before_sha) -> Optional[str]`: `archive/versions/<id>/*.json` 중 `content`의 해시가 같은 것(이름순 마지막)의 상대 경로.

- [ ] **Step 1: 실패하는 테스트**

```python
def test_apply_pending_fresh(store)              # create 2·update 1 → 노트 생김, Applied 3, update version 있음
def test_apply_pending_twice_same_result(store)  # 같은 pending을 두 번 → 두 번째는 쓰기 0회, Applied 같음(version 포함)
def test_reapply_after_partial(store)            # create 1만 된 상태(직접 store.create(note_id=…)) → 나머지만 적용
def test_update_version_only_saved(store)        # 사본만 있고 노트는 그대로 → 다시 고침, 사본 내용 같음
def test_reapply_keeps_op_errors(store)          # 없는 id update → 두 번 모두 같은 오류
def test_oserror_raises_apply_aborted(store, monkeypatch)   # 두 번째 쓰기 OSError → ApplyAborted(applied 1개)
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 추출 판단 저장과 멱등 적용`

---

### Task 6: `extract(ctx)` 단계

**Files:**
- Modify: `src/sb/extract/__init__.py`
- Test: `tests/test_extract_step.py`

**흐름:**
1. `read_marks`. `pending`이 있으면 먼저 그것을 끝낸다(아래 4–7). LLM을 부르지 않는다.
2. 세션을 읽고 묶음을 만든다. 새 줄이 없으면 `StepResult("ok", "새 수집함 없음", {...})`.
3. 묶음마다(`MAX_CALLS`까지): 프롬프트 → `ctx.llm(prompt, RESPONSE_SCHEMA)` → `prepare` → `make_pending` → `marks.pending = pending; write_marks`.
4. `apply_pending`. `ApplyAborted`면 `e.applied`를 보고에 더하고(reason은 op의 reason) `report.save()` 후 다시 낸다.
5. `events`를 `usage_file(ctx.cfg)`에 한 줄씩 `append_jsonl`.
6. Applied마다 `ctx.report.add("extract", applied, reason)`(같은 항목이 이미 있으면 건너뜀) → `ctx.report.save()`.
7. 구간마다 `sessions[sid] = {"line": to, "head", "updated"}`, `pending = None` → `write_marks`(한 번).
8. 끝: 거부한 op·이벤트가 있으면 `ctx.report.note("추출: 거부 n건 (로그 참고)")`. `MAX_CALLS`로 남긴 세션이 있으면 `ctx.report.note("추출: 남은 수집함 n세션, 다음 실행에서 이어서")`. 로그에는 묶음마다 세션 id·줄 범위·만듦/고침/거부 건수만.
- `LlmError`·`StateError`는 그대로 낸다(단계 실패). 이미 끝낸 묶음은 표시가 옮겨져 있다.
- 결과: `StepResult("ok", "세션 n개, 만듦 a · 고침 b · 거부 c", {"sessions", "created", "updated", "rejected", "warnings", "events", "calls"})`.

- [ ] **Step 1: 실패하는 테스트** (가짜 `ctx.llm`: 프롬프트의 줄 번호를 보고 정해진 응답을 돌려주는 함수, `LlmResult`로 감쌈)

```python
def test_extract_creates_notes_and_moves_marks(ctx)    # 관찰·교정·일지 create → 노트, marks line == 줄 수, pending None
def test_extract_second_run_reads_only_new_lines(ctx)  # 줄 덧붙인 뒤 다시 → 프롬프트에 새 줄만, 앞부분은 맥락
def test_extract_updates_existing_note(ctx)            # update op → version 사본, 보고 action "update"
def test_events_written_with_line_ts(ctx)               # applied·marked → usage 줄 ts == 근거 줄 ts
def test_report_items_saved_per_chunk(ctx)              # 묶음 2개 → 첫 묶음 뒤 state/reports/<date>.json에 항목
def test_bad_ops_noted_not_fatal(ctx)                   # 거부 op 1 → 나머지 적용, report.note
def test_llm_error_fails_step_keeps_done_chunks(ctx)    # 두 번째 묶음에서 LlmError → 예외, 첫 묶음 표시는 옮겨짐
def test_apply_aborted_reports_and_reraises(ctx, monkeypatch)
    # 노트 쓰기 OSError → ApplyAborted, 보고에 적용분, pending 남음 → 다음 실행이 이어서 하고 중복 노트 없음
def test_max_calls_leaves_rest(ctx)                     # MAX_CALLS=1 → 한 묶음만, 보고 note "남은 수집함"
def test_pending_resumed_without_llm(ctx)              # pending이 있으면 llm을 부르지 않고 적용
def test_log_has_no_content(ctx)                        # 로그에 수집함 글·노트 본문이 없음
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 추출 단계`

---

### Task 7: `close_sessions(ctx)` 단계

**Files:**
- Modify: `src/sb/extract/__init__.py` (필요하면 `sessions.py`)
- Test: `tests/test_extract_step.py`

**흐름:** `inbox/`의 세션마다
- 옮김 조건: `is_complete`이고, `partial`이 아니고, `start_line == len(lines)`이고, `pending`에 그 sid가 없다.
- 옮기기: `archive/inbox/<sid>.jsonl`(있으면 `<sid>.<n>.jsonl`)로 `fsio.move` → `marks.sessions`에서 sid를 지움 → `write_marks`. 여러 세션이면 표시 쓰기는 끝에 한 번.
- 옮긴 뒤 표시를 지우기 전에 끊겨 남은 표시는, 그 표시가 가리키던 파일(첫 줄 지문이 같음)이 `archive/inbox/`에 있을 때만 지운다. inbox 파일이 잠깐 안 보인다고 지우면 처음부터 다시 추출하게 되기 때문이다.
- 결과: `StepResult("ok", "옮긴 세션 n개", {"closed": n})`. 로그에 sid와 옮긴 경로.

- [ ] **Step 1: 실패하는 테스트**

```python
@pytest.mark.parametrize("complete,at_end,partial,pending,moved", [
    (True, True, False, False, True), (True, False, False, False, False),
    (False, True, False, False, False), (True, True, True, False, False), (True, True, False, True, False)])
def test_close_table(...)
def test_close_name_taken_uses_suffix(ctx)       # archive/inbox/<sid>.jsonl 있음 → <sid>.2.jsonl
def test_resumed_session_new_file_extracts_from_start(ctx)
    # 옮긴 뒤 같은 sid로 새 inbox 파일 → extract가 0부터, 프롬프트에 archive 경로 안내
def test_mark_left_after_move_is_harmless(ctx)   # 옮긴 뒤 끊겨 남은 표시 → 같은 id 새 파일은 0부터
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 완료 세션 정리`

---

### Task 8: 끊김 표 테스트 (D1)

**Files:**
- Create: `tests/test_extract_crash.py`

**방법:**
- `Crash(BaseException)`: `except Exception`에 잡히지 않아 프로세스가 죽은 것과 같다.
- 쓰기 함수(`atomic_write_text`, `append_jsonl`, `move`)를 `sys.modules`의 `sb.*` 모듈 속성까지 모두 바꿔 끼워, k번째 쓰기 **직전**에 `Crash`를 낸다.
- 기준: 한 번에 돈 결과. 같은 수집함(세션 2개, 묶음 2개, create·update·applied·marked·완료 세션 1개 포함)과 같은 가짜 LLM(같은 입력 → 같은 응답)으로 `extract` → `close_sessions`. 쓰기 횟수 N을 센다.
- k = 0…N마다: 새 임시 brain에서 k번째에 끊고, 새 `NoteStore`·새 `Report`(새 run_id, 같은 날)로 `extract` → `close_sessions`를 다시 돌린다.
- 견줌(정규화: 노트 id는 경로순 이름표로, run_id는 뺌):
  - 노트 파일 집합과 내용
  - 고치기 전 내용 사본: `(노트, action, content)` 집합 (같은 내용 사본이 하나 더 있는 것은 허용)
  - usage 줄 집합
  - 보고 항목 `(stage, action, 노트, type, reason)` 목록 (중복 없음)
  - `marks.json`의 `sessions`와 `pending == None`
  - `inbox/`·`archive/inbox/` 파일 이름과 내용
- 덧붙여 두 번 끊기(k번째에 끊고, 다시 돌다 j번째에 또 끊음)를 몇 개 고른 (k, j)로 본다.

- [ ] **Step 1: 테스트 작성** — `@pytest.mark.parametrize("k", range(N + 1))`(N은 기준 실행에서 센 값을 모듈 상수로 고정하고, 기준 실행이 그 값과 같은지도 단언)
- [ ] **Step 2: 실행** — 실패하면 Task 5·6·7로 돌아가 원인을 고친다
- [ ] **Step 3: Commit** — `test: 추출이 어느 쓰기 지점에서 끊겨도 같은 결과`

---

### Task 9: 가짜 claude로 루틴 한 번, 문서

**Files:**
- Test: `tests/test_extract_step.py` (통합 1개)
- Modify: `docs/notes/stage2-base-carryover.md`(처리 결과 한 줄씩)

- [ ] **Step 1: 통합 테스트** — `SB_CLAUDE_BIN`을 `tests/fake_claude.py`로, `FAKE_CLAUDE_OUT`에 고정 응답(`structured_output`에 ops·applied). `routine.run(steps=(("extract", "sb.extract:extract"), ("sessions", "sb.extract:close_sessions")))`, FileMessenger. 확인: 노트 생김, 보고 노트의 "단기기억" 절, 메시지 요약의 건수, `last-run` ok, 가짜 claude가 받은 argv에 `--json-schema`와 읽기 도구만, stdin에 줄 번호.
- [ ] **Step 2: 전체 테스트** — `.venv/bin/python -m pytest -q -W error::ResourceWarning` / Expected: all passed
- [ ] **Step 3: 문서** — carryover 문서에 important 1·2, nit 5 처리와 나머지 nit의 받지 않은 이유. 2c에 넘기는 계약(아래) 기록.
- [ ] **Step 4: Commit** — `docs: 2a 처리 결과와 2c에 넘기는 계약`

### Task 10: 제외 기록 → 관찰 판단 (결정 4)

**Files:**
- Modify: `src/sb/extract/prompt.py`, `src/sb/extract/__init__.py`, `src/sb/prompts/extract.md`
- Test: `tests/test_extract_step.py`, `tests/test_extract_crash.py`

**흐름:**
- 새로 제외된 항목: `exclusions(cfg)` 중 키 `(date, n, at)`가 `marks.json`의 `exclusions_seen`에 없는 것.
- 세션 줄이 없는 따로 묶음의 "새로 제외된 것" 절로 준다(리뷰 1-1: 세션과 섞으면 관계없는 세션이 관찰의 근거로 붙는다). 많으면 상한 안에서 여러 묶음으로 나눈다. LLM은 관찰로 남길지 판단해 같은 `ops`(observation create, 또는 기존 관찰 update)로 돌려준다. 회사 규칙을 따른 제외처럼 내 선택이 아닌 것은 만들지 않는다.
- 그 묶음의 `pending`에 처리한 키를 적고, 표시를 옮기는 같은 쓰기에서 `exclusions_seen`에 더한다. 그래서 끊겨도 한 번만 판단한다(다시 적용 규칙 그대로).
- 제외 뒤 되돌린(undo) 항목은 `active_exclusions`에서 빠지므로 새로 판단하지 않는다. 이미 만든 관찰은 그대로 둔다(그때의 결정 기록).
- 보고에는 다른 추출 항목처럼 `extract` 단계로 올라간다.

- [ ] **Step 1: 실패하는 테스트**

```python
def test_new_exclusion_offered_once(ctx, monkeypatch)    # 제외 1건 → 첫 실행 프롬프트에 있음, 두 번째 실행에는 없음
def test_exclusion_only_chunk_when_no_inbox(ctx, monkeypatch)
def test_exclusion_observation_created(ctx, monkeypatch)  # 가짜 LLM observation create → 노트, 보고 항목
# test_extract_crash.py 기준 시나리오에 제외 1건을 더해 끊김 표가 그대로 통과
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 제외 기록을 관찰로 판단 (D76)`

---

## 2b 의존 (제외 기록)

- 2b가 아직 병합 전이므로, 2a는 예시 공급을 한 곳에 두고 주입받는다.
  - `sb.extract.prompt.exclusions(cfg) -> List[dict]`: `sb.exclude`를 그때 import해 `active_exclusions(cfg)`를 부른다. `sb.exclude`가 없으면(2b 병합 전, `ImportError`) 빈 목록이다. `excluded.jsonl`을 대신 해석하지 않는다.
  - 테스트는 이 함수를 monkeypatch로 바꿔 예시가 프롬프트에 들어가는지 본다. 2b 병합 뒤에는 코드 변경 없이 이어진다.
  - 2b 병합 뒤 통합 테스트 하나(2b 계획서의 줄 형식으로 `excluded.jsonl`을 만들고 extract 프롬프트에 예시가 들어감)를 더한다. 병합 순서에 따라 나중 브랜치가 더한다.
  - (2b에서 함, 2026-12-09) 2b가 병합되며 `exclusions(cfg)`의 `ImportError` 대체를 없애고 `sb.exclude.active_exclusions`를 바로 쓴다(2a 리뷰 1-8). 통합 테스트는 `tests/test_exclude.py::test_extract_prompt_reads_2b_exclusions`.
- 프롬프트에 쓰는 키는 `stage`·`action`·`title`·`type`·`reason`뿐이다. 다른 키가 바뀌어도 2a는 영향이 없다.

## 2c에 넘기는 계약

- usage를 합칠 때 같은 줄(`ts`·`id`·`event`가 같음)은 한 번으로 센다. 2a는 끊긴 뒤 다시 적용하면 같은 이벤트를 다시 덧붙인다(근거 줄의 `ts`를 써서 줄이 같다). 다른 기기에서 다시 돌면 다른 기기 파일에 들어가므로, 파일을 합친 뒤 센다.
- 2a가 만드는 관찰 노트의 `sessions`는 LLM이 밝힌 근거 세션 id다. 스크립트는 추측해 채우지 않는다(리뷰 1-1). 제외 기록에서 나온 관찰처럼 근거가 세션 줄이 아니면 `sessions`가 없다. 2c 패턴 생성은 `sessions`가 없는 관찰을 "서로 다른 세션"으로 세지 않는다.
- `state/extract/marks.json`은 2a만 쓴다(Task 10을 하면 `exclusions_seen` 키가 더해진다).

## 결정 (계획 승인, 매니저 경유 사용자 결정 2026-12-09)

1. **D1 방식 → A.** 판단을 `marks.json`의 `pending`에 먼저 저장하고(새 노트 id를 미리 정하고 update 대상 해시를 적음) 적용한다. 끊기면 LLM을 다시 부르지 않고 저장된 판단을 다시 적용한다. 고르지 않은 것:
   - B(노트에 출처를 적고 같은 출처면 건너뜀): LLM 응답이 매번 달라 일부만 적용된 묶음의 나머지를 잃고, 노트 형식이 바뀐다.
   - C(표시를 먼저 옮김): 끊기면 한 묶음을 잃어 D1의 "같은 결과"가 아니다.
2. **작업 일지 이름 → A.** hook이 수집함 항목에 `project`(그 기기에서 계산한 `project_name(cwd)`)를 적는다. 추출은 `project`가 없는 옛 항목만 `project_name(cwd)`로 대신한다. B(추출 기기에서 계산)는 다른 기기의 worktree 세션에서 일지가 갈려 고르지 않았다.
3. **usage 중복 줄 → A.** 2c가 같은 줄(`ts`·`id`·`event`)을 한 번으로 센다("2c에 넘기는 계약"). B(표시 뒤에 이벤트를 씀)는 끊기면 승급 점수를 잃어 고르지 않았다.
4. **제외 기록 → 관찰은 2a가 맡는다.** Task 10을 한다(2b 제안을 사용자가 받음).
5. **공통 파일 변경은 전부 승인.** 단, 버전(`__version__`)은 트랙 병합 때마다 매니저가 main에서 올린다. 2a 브랜치에서는 올리지 않는다.
6. **(참고) 단계 안 저장소 I/O의 시간 제한.** 2-0 뼈대는 단계 함수 호출을 `_within`으로 감싸지 않는다. 2a도 더하지 않는다. 사전 점검을 지난 뒤 단계 중간에 드라이브가 멈추는 일은 드물고, 멈추면 lock TTL(30분) 뒤 다른 기기가 넘겨받는다. 필요해지면 2-0 뼈대(공통)에서 단계마다 감싼다.

## 이 계획이 정한 것 (설계 "구현 때 정할 것" 중 2a 몫)

| 항목 | 정한 것 |
| --- | --- |
| 추출 표시 형식 | `state/extract/marks.json`: 세션마다 완전한 줄 수와 첫 줄 지문, 그리고 적용 중인 판단(`pending`) 하나 |
| 수집함 읽기 | 줄바꿈으로 끝난 줄만. 깨진 줄은 건너뛰되 센다 |
| 끝난 수집함 이름 | `archive/inbox/<sid>.jsonl`, 겹치면 `<sid>.<n>.jsonl` |
| LLM 호출 단위 | 여러 세션의 새 줄을, 렌더한 프롬프트가 80,000자를 넘지 않게 묶어 한 번. 새 제외 항목은 따로 묶음. 한 실행 20번까지 |
| 이벤트 | `applied`는 LLM이 줄 번호와 함께, `marked`는 스크립트가 sb-note mark 줄에서. `ts`는 근거 줄의 `ts` |
| 같은 노트 두 번 고침 | 한 판단 안에서는 하나로 접는다 |
| 관찰의 `sessions` | LLM이 근거 세션을 밝힌다. 스크립트는 채우지 않는다(리뷰 1-1) |
| 프롬프트 | `src/sb/prompts/extract.md` 초안. 판단 기준은 데이터가 쌓인 뒤 맞춘다 |

## 리뷰 1에서 넘긴 것

사용자 결정(2026-12-09): 리뷰 1의 1·3·4·6은 고치고, 아래는 고치지 않고 넘긴다.

| 지적 | 내용 | 넘기는 곳 |
| --- | --- | --- |
| 2 `extract/__init__.py:133` | 보관한 세션이 다른 기기 동기화로 inbox에 되살아나면(같은 첫 줄) 표시가 없어 0부터 다시 추출해 중복이 생긴다. 보관과 다른 기기의 이어 쓰기가 겹쳐야 생긴다. 대책 예: 표시 대신 tombstone | 2c 계획이 받는다 |
| 5 `extract/__init__.py:74` | 결과의 세션 수가 묶음마다 더해져 많게 나온다(표시만) | 넘김 |
| 7 `extract/__init__.py:116` | `archive/` 아래를 내려받지 않고 읽는다(끊긴 뒤 복구 경로만) | 넘김 |
| 8 `extract/prompt.py:186` | `exclusions()`가 `sb.exclude` 안의 ImportError도 삼킨다 | 2b 병합 때 매니저가 정리 |

## 리뷰 2(수정분 5773547..8b850f3)에서 넘긴 것

사용자 결정(2026-12-09): important가 2c 집계에서만 피해를 내므로 고치지 않고 병합했다. 아래는 2c 계획이 받는다(매니저 기록).

| 지적 | 내용 | 넘기는 곳 |
| --- | --- | --- |
| important `extract/prompt.py:286` | 관찰의 `sessions`를 LLM 값 그대로 저장한다. 묶음에 없던 id(지어낸 id 등)도 들어간다 | 2c: 패턴 집계는 실제로 있는 세션(inbox·archive/inbox 파일)의 id만 센다 |
| nit `extract/prompt.py:181` | `segment_project`는 OSError·ValueError만 잡는다(hook은 모든 예외). project 없는 옛 줄에서 다른 예외가 나면 추출이 매일 실패 | 2c 또는 다음 2a 손질 때 hook과 같은 안전 함수로 |
| nit `extract/prompt.py:289` | 제외 묶음의 관찰(근거가 세션이 아님)에도 "sessions가 없음" 경고가 남는다(로그 소음) | 넘김 |
| nit `extract/prompt.py:286` | 세션 하나짜리 묶음의 자동 채움을 다시 넣자는 제안 | 받지 않음. 리뷰 1에서 뺀 것을 되돌리는 지적이다. "스크립트는 추측하지 않는다"를 유지한다 |
| nit `extract/prompt.py:243` | `build_prompt`가 자리표시를 차례로 바꿔, 제외 사유에 `{{sessions}}` 글자가 있으면 블록이 두 번 들어간다 | 넘김 |
| nit `extract/prompt.py:154` | 구간 머리 필드(device·경로·sid·project)에는 조각 상한이 없다 | 넘김 |
| nit `hooks.py:63` | `_project`가 모든 예외를 기록 없이 삼킨다 | 넘김 |
| nit `extract/__init__.py:104` | 남은 제외 묶음이 보고의 "남은 일"에 세어지지 않는다 | 넘김 |
| nit `hooks.py:235` | cwd가 글이 아니면 끄기 판정이 env 표지만으로 된다 | 넘김(env 표지가 1차 방어) |
