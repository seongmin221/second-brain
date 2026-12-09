# Second Brain 2c(정리) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task (Native, 한 세션). Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 루틴 단계 6–10과 버튼 답 처리기를 채운다. 진입점 이름(`STEPS`·`ANSWER_HANDLERS`가 가리키는 것)은 유지한다.
- 6 `update_patterns`: 관찰 → 패턴. 기존 패턴에 근거·반증을 더한다(D19, D60). 반증이 쌓이면 질문.
- 7 `usage_and_archive`: 기기별 usage를 합쳐 집계하고, 단기기억 보관 규칙(D73)과 대체 보관을 적용하고, 장기기억 강등 후보를 질문으로 만든다(D40).
- 8 `promote`: 종류별 문턱으로 후보를 뽑고 LLM 판단으로 하루 10건까지 올린다. 인덱스가 차면 `promote_full` 질문(D74, D81).
- 9 `rebuild_indexes`: `base/index.md`, `important/index.md`(상한 안), `topics/<태그>.md`, `.base` 뷰(D23, D24, D34, D81).
- 10 `lint`: 주 1회. 중복 합치기·모순 보관·비슷한 태그 합치기·분명한 깨진 링크 고치기, 고아·겹치는 이름은 보고만(D34, D80).
- 버튼 답 `on_demote_answer`·`on_counter_evidence_answer`·`on_promote_full_answer`.
- **어느 지점에서 끊겨도 다시 돌리면 같은 결과다(D1).** 이미 옮긴 노트를 또 옮기지 않고, 보고 항목을 잃거나 두 번 올리지 않고, LLM을 두 번 불러 다른 판단을 적용하지 않는다.

LLM 판단 기준(패턴·승급·lint 프롬프트)은 노트가 쌓인 뒤 맞춘다. 2c는 뼈대, 프롬프트 초안, 가짜 LLM 응답 테스트까지 한다.

**Architecture:** `src/sb/curate/` 패키지 안에서 끝낸다.
- 단계마다 **계획(actions)을 먼저 저장하고 적용한다**(2a 결정 1의 방식을 2c에 맞게 줄임). 계획은 LLM 판단이든 규칙 판정이든 같은 꼴의 action 목록이다: `create`·`update`·`archive`·`move_tier`.
  1. 계획을 만든다(LLM 판단 또는 규칙. 아무것도 쓰지 않음).
  2. `state/curate/journal.json`의 `pending`에 적는다. 새 노트 id는 미리 정하고, 바꿀 노트의 지금 파일 해시를 적는다.
  3. action마다 "이미 됐는가"를 파일로 판정하고, 안 된 것만 적용한다.
  4. 보고 항목을 더하고(같은 항목은 한 번) 보고 JSON을 저장한다. 질문을 기록하고, `decisions.json` 변경을 쓴다.
  5. `pending`을 지우고 그 단계를 "오늘 끝남"(`done`)에 더한다(한 번의 원자적 쓰기).
- 단계 시작 때 `pending`이 남아 있으면(어느 단계 것이든) LLM을 부르지 않고 먼저 끝낸다. 오늘 `done`에 있는 단계는 다시 하지 않는다. 그래서 끊긴 뒤 다시 돌아도 LLM 판단을 두 번 받지 않는다.
- 인덱스 재생성은 노트에서 다시 계산하는 순수 함수이고, 내용이 바뀐 파일만 쓴다. journal을 거치지 않는다.
- 버튼 답 처리기는 효과가 모두 "목표 상태면 건너뜀"이고, 마지막 쓰기로 `decisions.json`의 `applied`에 qid를 적는다. 처리기 안에서 끊겨 `answered`로 남은 질문은 루틴 7단계 첫머리가 `applied`에 없는 것만 다시 적용한다(2b 계약).

**Tech Stack:** Python 3.9 표준 라이브러리. 테스트는 pytest(`.venv/bin/python -m pytest -W error::ResourceWarning`). LLM은 2-0의 `ctx.llm`(= `llm.run_json`, sonnet, 읽기 도구만).

**Spec:**
- 설계 문서 "계층", "나에 대한 지식: 관찰과 패턴", "장기기억 승급과 강등", "사용 기록, 보관", "계층별 사용 방식과 검색", "노트 스키마", "중앙 루틴 단계" 6–10, "제외 처리", "공통 규칙", "구현 때 정할 것"
- 의사결정 D19, D23, D24, D34, D40, D43, D44, D60, D72, D73, D74, D76, D79, D80, D81
- 2-0 계획서 `docs/plans/2026-12-07-stage2-base.md`의 "2a·2b·2c 개요"의 2c, "트랙별 담당 파일", Global Constraints
- `docs/notes/stage2-base-carryover.md` (nit 3, ApplyAborted 계약, "끊겨도 같은 결과", "2a가 2c에 넘기는 계약")
- 2a 계획서 `docs/plans/2026-12-09-stage2a-extract.md` ("다시 적용 규칙", "2c에 넘기는 계약", "리뷰 1·2에서 넘긴 것")
- 2b 계획서 `docs/plans/2026-12-09-stage2b-slack.md` (Task 2 "제외 처리 표", Task 5, "2a·2c로 넘기는 계약")

## Global Constraints

- 2-0 Global Constraints 전부(3.9 표준 라이브러리, `from __future__ import annotations`, 파일 쓰기는 `sb.fsio`로만, 노트 변경은 `NoteStore`로만, LLM은 판단만).
- 2c가 쓰는 곳은 다음뿐이다.
  - 노트: `ctx.store`(`NoteStore`)의 `create`·`update`·`archive`·`move_tier`
  - 루틴이 만드는 목록 파일: `base/index.md`, `important/index.md`, `topics/<태그>.md`, `views/<이름>.base` — `sb.fsio.atomic_write_text`(아래 "공통 파일 변경" 2: 노트가 아닌 생성 파일이라 NoteStore를 거치지 않는다)
  - `state/curate/journal.json`, `state/curate/decisions.json`: `sb.state.write_json`
  - 보고: `ctx.report.add`·`save`·`note`
  - 질문: `sb.messenger.record_question`(qid는 계획 때 정해 pending에 적음)
- 2c는 `state/excluded.jsonl`(2b)을 `sb.exclude.active_exclusions(cfg)`로만 읽는다. `state/extract/marks.json`(2a)은 읽지 않는다. 실제 세션 id는 `inbox/`·`archive/inbox/` 파일 이름에서 얻는다(`sb.extract.sessions.list_sessions`·이름 규칙을 읽기만 함).
- 버튼 답 처리기는 봇 lock(TTL 5분) 안에서 불린다. LLM을 부르지 않는다. 노트 저장소를 한 번 읽고(scan) 옮기기 몇 개와 장기 인덱스 다시 쓰기만 한다.
- 실행 로그에는 노트 id·상대 경로·건수만 남긴다. 노트 내용·관찰 글은 남기지 않는다(D25, D49).
- 버전(`__version__`)은 올리지 않는다. `state/curate/` 새 형식이라 minor를 올려야 하지만 매니저가 병합 때 main에서 올린다.
- 숫자 시작값(운영하며 조정, D9):
  - 보관: 일반 노트·패턴·교정·기각 `UNUSED_DAYS = 90`, 관찰 `OBSERVATION_DAYS = 365`, 작업 일지 `PROJECT_DAYS = 90`
  - 패턴 생성: 점수 `PATTERN_SCORE = 6`, 서로 다른 실제 세션 `PATTERN_SESSIONS = 2`
  - 장기 승급: 패턴 점수 `PROMOTE_PATTERN_SCORE = 12`·서로 다른 날 `PROMOTE_PATTERN_DAYS = 3`·최근 반증 기간 `COUNTER_RECENT_DAYS = 90`, 일반 노트·기각 사용 점수 `PROMOTE_USAGE = 3`(최근 90일, applied 1·marked 3), 하루 `PROMOTE_PER_DAY = 10`, LLM에 한 번에 줄 후보 `PROMOTE_CANDIDATES = 20`
  - 반증 질문: 확인하지 않은 반증 점수 `COUNTER_ASK = 3`
  - 장기 인덱스: 줄 `INDEX_LINES = 180`(200줄 중 작업 일지 "현재 상태" 몫 20줄을 남김), 글자 `INDEX_CHARS = 9,500 − 안내(꺼짐 줄 포함) − "## 장기기억" 머리 − 현재 상태 몫 1,500 ≈ 7,594`(`sb.session_start`의 상수로 계산), 본문을 넣는 항목 하나 `ITEM_CHARS = 600`, 상한 늘리기 한 번 `+20줄`
  - 질문: 한 실행에 강등 `MAX_DEMOTE_QUESTIONS = 5`, 자리 부족 `MAX_FULL_QUESTIONS = 3`, "유지" 뒤 다시 묻지 않는 기간 `KEEP_DAYS = 90`
  - 프롬프트 전체 상한 `PROMPT_CHARS = 80_000`(2a와 같음). 넘는 입력은 최근 것부터 담고 나머지는 다음 날
  - lint: 중복 후보 쌍 `LINT_PAIRS = 40`, 태그 합치기로 고칠 노트 `LINT_TAG_NOTES = 50`
  - LLM: `llm.DEFAULT_MODEL`(sonnet), `DEFAULT_MAX_TURNS`(30), `DEFAULT_TIMEOUT`(900초)

## Review Focus

실제로 일어나는 경우 위주다.

1. **끊긴 뒤 다시 돌기(D1).** 로그아웃·종료·`kill`로 단계 6–10 중간에 끊긴 뒤 다음 깨우기가 다시 돈다. → 최종 노트·고치기 전 내용·보고 항목·질문·journal·decisions·인덱스가 한 번에 돈 것과 같다. 옮긴 노트를 또 옮기지 않고, 끝낸 단계의 LLM을 다시 부르지 않는다. Task 10의 표 테스트가 모든 쓰기 지점에서 고정한다.
2. **LLM이 틀린 판단을 줌.** 없는 관찰 id, 문턱 미달 패턴, 지어낸 세션 id(2a 리뷰 2 important), 이미 장기인 노트의 승급, 합치기 두 쪽이 같은 노트, 없는 태그. → 그 판단만 거부하고 로그·보고에 건수를 남긴다. 나머지는 적용한다. Task 5–8이 고정한다.
3. **사람이 Obsidian에서 고친 노트.** frontmatter가 깨진 노트(scan의 `problems`), `pinned`, 손으로 옮긴 노트 → 깨진 노트는 건너뛰고, `pinned`는 보관·강등 후보에서 빠진다. Task 2·5가 고정한다.
4. **장기기억 상한(D81).** 승급은 인덱스가 상한을 넘게 하지 않는다. 재생성은 먼저 긴 항목을 요약 한 줄로 줄인다. 그래도 넘치면 강등 질문을 만들고, 자동으로 내리지 않는다. Task 4·5·7이 고정한다.
5. **제외한 것이 다음 날 다시 되지 않음(D76).** 미사용 보관을 제외하면 다음 날 다시 보관하지 않는다. 승급을 제외하면 그 뒤 새 사용이 문턱을 넘을 때만 다시 후보다. lint 합치기를 제외하면 그 노트가 바뀌기 전에는 다시 합치지 않는다. Task 2·5·7·8이 고정한다.
6. **버튼 답 처리기가 두 번 불리거나 중간에 끊김.** → 효과가 한 번 적용한 것과 같다. 끊겨 `answered`로 남은 질문은 다음 루틴이 마저 한다. Task 9·10이 고정한다.

---

## File Structure

```
src/sb/curate/__init__.py   # 진입점 6개 단계·3개 처리기 (수정, stub 채움)
src/sb/curate/facts.py      # 새: usage 합치기(같은 줄 한 번), 실제 세션, 노트 활동 시각, 계층 이동 시각, 제외 색인, 관찰 점수(D19)
src/sb/curate/journal.py    # 새: journal.json(pending·done), action 멱등 적용, 보고·질문·decisions 커밋, CurateAborted
src/sb/curate/indexes.py    # 새: base·important·topics·views 렌더와 쓰기, 장기 인덱스 상한 계산
src/sb/curate/archive.py    # 새: 7단계 — 버튼 답 다시 확인, 보관 규칙, 대체 보관, 강등 질문
src/sb/curate/patterns.py   # 새: 6단계 — 프롬프트, 응답 스키마, 검사(점수·세션), 반증 질문
src/sb/curate/promote.py    # 새: 8단계 — 후보, 프롬프트, 자리 확인, promote_full 질문
src/sb/curate/lint.py       # 새: 10단계 — 규칙 점검, 프롬프트, 합치기·모순·태그·링크 action
src/sb/curate/answers.py    # 새: decisions.json, 버튼 답 효과(멱등), 처리기 본체
src/sb/prompts/curate_patterns.md, curate_promote.md, curate_lint.md   # 새: 프롬프트 초안
tests/curate_util.py        # 새: 노트·usage·세션 만드는 도우미, 가짜 LLM
tests/test_curate_facts.py, test_curate_journal.py, test_curate_indexes.py, test_curate_archive.py,
tests/test_curate_patterns.py, test_curate_promote.py, test_curate_lint.py, test_curate_answers.py,
tests/test_curate_crash.py
```

공통 파일·2a 파일 변경(승인됨, 아래 "공통 파일 변경"):
```
src/sb/routine.py             # carryover nit 3: id 없는 .md 사본을 "사본"으로 (결정 2)
src/sb/messenger/__init__.py  # answered_questions(cfg) 공개 함수 (버튼 답 다시 확인)
src/sb/notes.py               # 교정(correction)에 sessions 필드 (결정 4)
src/sb/prompts/extract.md     # 2a: 교정에도 근거 세션을 밝힘 (결정 4)
src/sb/extract/prompt.py      # 2a: 교정 sessions 없음 경고, update의 sessions는 기존 값에 더함 (결정 4)
tests/test_routine.py, tests/test_messenger.py, tests/test_notes.py, tests/test_extract_prompt.py
```

### brain 저장소 안 새 경로 (설계 "폴더와 파일 이름" 중 2c 몫)

| 경로 | 형식 | 쓰는 것 |
| --- | --- | --- |
| `state/curate/journal.json` | 아래 | 정리 단계 6·7·8·10 |
| `state/curate/decisions.json` | 아래 | 버튼 답 처리기, 루틴 7단계(다시 확인)·6단계(고쳐 쓰기 끝) |
| `topics/<태그>.md` | 태그마다 `- [[제목]] — summary` 목록 | 9단계 |
| `views/<이름>.base` | Obsidian Bases YAML(장기기억, 단기기억, 관찰, 패턴, 작업 일지, 보관) | 9단계 (내용이 고정, 다를 때만 씀) |

```json
{"v": 1, "date": "2026-12-09", "done": ["patterns", "usage_archive"],
 "pending": null}
```

- `done`: `date`(그 기기 로컬 날짜)에 끝낸 단계. `date`가 오늘이 아니면 빈 것으로 본다.
- `pending`: 저장했지만 아직 다 적용하지 않은 계획 하나. 없으면 `null`.

```json
{"step": "promote", "stage": "promote", "date": "2026-12-09", "run_id": "…", "saved_at": "…",
 "actions": [
   {"do": "move_tier", "id": "20261201-ab12", "to": "important", "before": "<sha256>", "reason": "…"},
   {"do": "create", "op": {"op": "create", …}, "id": "20261209-zz01", "reason": "…"},
   {"do": "update", "op": {"op": "update", …}, "before": "<sha256>", "reason": "…"},
   {"do": "archive", "id": "…", "why": "미사용", "before": "<sha256>", "reason": "90일 동안 쓰지 않음"}],
 "questions": [{"qid": "promote_full-20261209-k3x1", "kind": "promote_full", "text": "…", "options": [...], "payload": {...}}],
 "decisions": {"revise_done": ["<pattern id>"]},
 "errors": ["2: 없는 관찰 id: …"], "notes": ["패턴: 문턱 미달로 거부 1건"]}
```

```json
{"v": 1,
 "applied": {"<qid>": "2026-12-09"},
 "keep": {"<note id>": "2026-12-09"},
 "skip": {"<note id>": {"date": "2026-12-09", "sessions": []}},
 "counter_ack": {"<pattern id>": ["<관찰 id>", …]},
 "revise": {"<pattern id>": "2026-12-09"},
 "lines_raised": ["<qid>", …]}
```

- `applied`: 효과를 끝까지 적용한 버튼 답. 90일 지난 것은 지운다.
- `keep`: 강등 질문에 "유지"한 날. `KEEP_DAYS` 동안 그 노트를 다시 묻지 않는다.
- `skip`: `promote_full`에 "올리지 않음"한 날과 그때의 `sessions`(교정). 그 뒤의 사용·근거만 승급 점수로 센다.
- `counter_ack`: 반증 질문에 "유지"했을 때 그때까지의 반증 관찰. 이것은 다시 세지 않는다.
- `revise`: 반증 질문에 "고쳐 쓰기"한 패턴. 다음 6단계가 LLM에 다시 쓰게 하고 지운다.
- `lines_raised`: "상한 늘리기" 답. 줄 상한은 `INDEX_LINES + 20 × 개수`. 글자 상한은 Claude Code 제약이라 늘리지 않는다(D81).

---

## 다시 적용 규칙 (D1의 중심)

action마다 "이미 됐는가"를 파일로 판정한다. 처음 적용과 다시 적용이 같은 함수다.

| action | 이미 됐는가 | 됐으면 | 아니면 |
| --- | --- | --- | --- |
| create | 미리 정한 `id`가 `store.ids`에 있다 | 그 노트로 `Applied("create")`(쓰지 않음) | `store.create(op, note_id=id)` |
| update | 대상 파일 해시가 `before`와 다르다 | `archive/versions/<id>/`에서 content 해시가 `before`인 사본을 찾아 `Applied("update", version=그 사본)` | `store.update(op)` |
| archive | 대상이 `archive/` 안에 있다 | 같은 방법으로 사본을 찾아 `Applied("archive", prev_path=보관 전 경로)` | `store.archive(id, why)` |
| move_tier | 대상이 이미 `to` 계층 폴더에 있다 | 같은 방법으로 사본을 찾아 `Applied("move_tier")` | `store.move_tier(id, to)` |
| 오류였던 판단 | – | errors에 남긴다 | – |

- 사본 찾기는 2a의 `sb.extract.journal.find_version(store, id, before)`·`text_sha`를 그대로 쓴다(읽기만, 2a 파일은 고치지 않음).
- 사본을 찾지 못하면 version 없이 만들고 로그에 남긴다. 그 보고 항목은 2b 제외 처리에서 "되돌릴 보관본 없음"이 된다(사람이 그 사이 노트를 고친 드문 경우).
- 보고 항목은 `(stage, action, note_id, path, version)`이 같은 항목이 이미 있으면 더하지 않는다(2a와 같음).
- 질문은 pending에 적은 qid로 `record_question`한다. 이미 있으면 그대로 둔다(2-0 동작).
- `decisions` 변경(예: 고쳐 쓴 패턴의 `revise` 지우기)은 집합 연산이라 다시 해도 같다.
- 마지막 쓰기 하나가 `pending = null`과 `done += [step]`을 함께 쓴다. "적용은 끝났는데 pending이 남음"이면 다음 실행이 다시 적용하고, 모든 action이 "이미 됨"으로 지나간다.

끊긴 지점별 결과:

| 끊긴 곳 | 다음 실행 |
| --- | --- |
| LLM 호출 중·pending 쓰기 전 | 남은 것 없음. 그 단계를 처음부터(LLM 다시) |
| pending 쓴 뒤 ~ 노트 쓰기 중간 | pending을 다시 적용. 된 action은 건너뛰고 사본을 찾아 보고에 잇는다 |
| update·archive·move_tier의 고치기 전 사본만 쓰고 노트는 아직 | 해시·위치가 그대로라 다시 한다. 같은 내용의 사본이 하나 더 남는다(해 없음, 되돌리기 결과 같음) |
| archive·move_tier에서 옮긴 뒤 새 글 쓰기 전 | `_move_then_write`가 실패 때 되돌리지만 프로세스가 죽으면 옮긴 자리에 옛 글이 남는다. 위치로는 "됨"이라 다시 쓰지 않는다 → 아래 "받아들이는 한계" 1 |
| 보고 저장 뒤 ~ journal 커밋 전 | 보고 항목은 이미 있어 더하지 않는다 |
| journal 커밋 뒤 | 그 단계는 오늘 끝났다. 다음 단계부터 |
| 인덱스 쓰기 중간 | 다음 실행이 같은 내용을 다시 계산해 다른 파일만 쓴다 |
| 처리기 안(봇) | 질문은 `answered`, `applied`에 qid 없음 → 다음 루틴 7단계 첫머리가 마저 한다(Task 9) |

받아들이는 한계(드묾, 근거와 함께):
1. **보관·계층 이동에서 옮긴 직후 끊김.** 노트는 새 자리에 있고 frontmatter의 `tier`·`archived_at`·`archived_reason`이 옛 값이다. 다시 적용은 위치로 "됨"이라 고치지 않는다(NoteStore에는 보관된 노트나 이미 옮긴 노트의 frontmatter만 고치는 길이 없다). 2c·SessionStart·검색·인덱스·뷰는 모두 폴더로 계층을 보므로(D72) 동작에는 지장이 없고 표시만 틀린다. lint가 "폴더와 tier가 다른 노트"를 보고에 남긴다(Task 8). 원자적 쓰기 두 번(`move` → 새 글 쓰기) 사이의 짧은 틈이다.
2. **끊긴 실행과 다시 도는 실행이 자정을 넘음.** 어제 날짜 pending은 오늘 다시 적용되고 보고 항목은 오늘 보고에 들어간다. 오늘 `done`은 비어 있으므로 그 단계가 오늘 몫을 또 돈다(어제 몫 + 오늘 몫, 2a의 한계와 같다).
3. **`ApplyAborted`로 실패한 날.** 적용분은 그날 보고에 올리고 단계를 실패로 만든다. pending은 남아 다음 실행이 이어서 한다. 다음 날 다시 적용하면 남은 action만 새로 하고, 이미 된 것은 다시 보고에 나온다(2a와 같음, 제외해도 같은 노트를 같은 방식으로 되돌림).

---

## 공통 파일 변경 (승인됨, 매니저 경유 사용자 결정 2026-12-09)

| 파일 | 무엇을 | 왜 | 대안 |
| --- | --- | --- | --- |
| 1. `messenger/__init__.py` | `answered_questions(cfg, kinds) -> List[Tuple[Question, dict]]` 공개 함수(답 기록 `{"value","by","at"}`과 함께). 기존 `_load_all`을 쓴다(10줄) | 처리기 안에서 끊겨 `answered`로 남은 질문을 2c가 찾아 마저 해야 한다(2b 계약). 질문 파일 형식은 2-0 소유라 2c가 직접 해석하지 않는다 | 2c가 `sb.messenger._load_all`(비공개)을 직접 부름 |
| 2. (코드 변경 없음, 규칙 예외) | `base/index.md`·`important/index.md`는 `base/`·`important/` 아래 `.md`지만 노트가 아니다(frontmatter 없음, 루틴이 만듦, D22). 2c가 `fsio.atomic_write_text`로 직접 쓴다. 그 자리에 id 있는 노트가 있으면 덮어쓰지 않고 보고에 남긴다 | 2-0 Global Constraints의 "base/·important/ 아래 .md에 직접 쓰지 않는다"의 예외를 분명히 한다. 설치기(`install.py`)도 같은 파일을 직접 만든다 | `NoteStore.write_index(rel, text)`를 notes.py에 더함 |
| 3. `routine.py` (결정 2) | `find_conflicts`: frontmatter `id`가 없는 노트 폴더 `.md`(목록 파일·사람이 만든 메모)는 노트가 아닌 파일처럼 이름 모양만으로 "사본"으로 본다(5줄) | carryover nit 3. 2c가 `base/index.md`·`important/index.md`를 매일 다시 쓰므로 iCloud 사본(`index 2.md`)이 생기기 쉽고, 지금은 매일 "의심"으로 보고된다 | 받지 않음 |
| 4. `notes.py` + 2a `prompts/extract.md`·`extract/prompt.py` (결정 4) | `ALLOWED_FIELDS["correction"]`에 `sessions`. 추출 프롬프트가 교정에도 근거 세션 id를 넣게 하고, `prepare`는 교정 create에 `sessions`가 없으면 관찰처럼 경고(거부 아님)한다. update op의 `meta.sessions`는 대상 노트의 지금 값에 더한다(순서 유지, 중복 없음) | 교정 승급 문턱 "같은 교정이 다른 세션에서 한 번 더"(D74)를 셀 수 있게 한다. update에서 더하는 것은 LLM이 새 세션만 주면 옛 근거 세션을 잃기 때문이다(관찰도 같은 규칙). 스크립트는 세션을 추측해 채우지 않는다 | 교정 문턱을 "다시 고친 사본"으로 어림(고르지 않음) |
| 5. `__init__.py` | (2c에서는 하지 않음) | `state/curate/` 새 형식이라 minor를 올려야 하지만 매니저가 병합 때 main에서 올린다 | – |

## carryover·2a·2b에서 받은 것

| 받은 것 | 처리 | 이유 |
| --- | --- | --- |
| carryover nit 3 `routine.py:155` | **받음**(결정 2, 공통 파일 변경 3) | 2c의 목록 파일이 이 경우를 매일 만든다. lint(주 1회)에서 받으면 매일 보고의 소음은 그대로라 원인 쪽(`find_conflicts`)을 고친다 |
| carryover nit 4·6·7 | 받지 않음 | 2c 경로가 아니다 |
| ApplyAborted 계약 | 지킴 | 2c도 action을 하나씩 적용한다. 쓰기 `OSError`면 `CurateAborted(ApplyAborted)`(done 목록 포함)를 내고, 단계가 적용분을 보고에 더해 `report.save()`한 뒤 다시 낸다. pending은 남긴다 |
| 끊겨도 같은 결과 (D1) | 지킴 | 위 "다시 적용 규칙", Task 10 |
| 2a: usage 같은 줄은 한 번 | 지킴 | 모든 `usage/*.jsonl`(사본 포함)을 합친 뒤 `(ts, id, event)` 집합으로 센다(Task 2) |
| 2a: `sessions` 없는 관찰은 서로 다른 세션으로 세지 않음 | 지킴 | 점수에는 넣고 세션 수에는 넣지 않는다(Task 2) |
| 2a 리뷰 2 important: 지어낸 세션 id | 지킴 | 실제 있는 세션(`inbox/<sid>.jsonl`, `archive/inbox/<sid>[.n].jsonl`)의 id만 센다(Task 2) |
| 2a 리뷰 1-2: 보관 세션이 inbox에 되살아남 | **GitHub issue #9로 넘김**(결정 3) | 고치지 않는다. 드물고, 생긴 중복 노트는 lint 중복 합치기가 받는다 |
| 2a 리뷰 2 nit `segment_project` | 받지 않음 | 2a 파일이다. 다음 2a 손질 때 |
| 2b: 처리기는 다시 불려도 같은 결과, 끊김은 2c가 자기 상태로 확인 | 지킴 | 효과마다 목표 상태면 건너뜀, `decisions.applied`, 7단계 다시 확인(Task 9) |
| 2b: 처리기는 lock 안, LLM 없음 | 지킴 | 처리기는 옮기기·기록·장기 인덱스 쓰기만 |
| 2b: 보고 항목은 제외 처리 표로 되돌릴 수 있음, `update`·`archive`·`restore`는 version, 합치기는 항목 둘 | 지킴 | 2c가 올리는 action은 `create`(패턴)·`update`·`archive`·`move_tier`뿐이고 모두 version을 남긴다. 합치기는 `update`(남는 노트)와 `archive`(대체)의 두 항목이다 |
| 2b: `excluded.jsonl`은 `active_exclusions`로 읽기만 | 지킴 | Task 2의 제외 색인 |

---

### Task 1: 공통 파일 (승인된 것만)

**Files:**
- Modify: `src/sb/messenger/__init__.py`, `src/sb/routine.py`, `src/sb/notes.py`, `src/sb/prompts/extract.md`, `src/sb/extract/prompt.py`
- Test: `tests/test_messenger.py`, `tests/test_routine.py`, `tests/test_notes.py`, `tests/test_extract_prompt.py`

**Interfaces (Produces):**
- `answered_questions(cfg, kinds: Collection[str]) -> List[Tuple[Question, dict]]`: status가 `answered`이고 kind가 `kinds` 안인 질문과 그 `answer`. 깨진 파일은 건너뛴다(`open_questions`와 같음).
- `find_conflicts`: 노트 폴더의 `.md` 중 id 있는 노트(정본·중복·사본 어디든)만 judge 판정을 쓴다. id가 없는 파일은 노트가 아닌 파일처럼 `looks_like_copy`면 "사본".
  - 원인: `judge`는 id가 없는 파일을 "id가 다름"으로 보아 SUSPECT로 판정한다. 노트가 아닌 `.md`에는 견줄 id가 없다.
  - 같은 원인의 다른 곳: `NoteStore.scan`(id 없는 파일은 `ids`에 들어가지 않음, 관계없음), `_free_name`(이름만 봄, 관계없음).
  - 불변식: **id가 없는 `.md`의 판정은 노트가 아닌 파일과 같다(이름 모양만).**
- 교정 `sessions`(결정 4):
  - `ALLOWED_FIELDS["correction"] = _GENERAL + ("sessions",)`. 필수는 아니다(옛 교정·제외에서 나온 교정).
  - `extract.md`: 교정도 관찰처럼 `sessions`에 근거 세션 id를 꼭 넣는다. 같은 교정이 다시 나와 기존 노트를 `update`하면 이번 세션 id를 `meta.sessions`에 넣는다.
  - `prepare`: 교정 create에 `sessions`가 없으면 경고(관찰과 같은 꼴). update op의 `meta.sessions`가 리스트면 대상 노트의 지금 `sessions` 뒤에 새 id를 붙인 합집합으로 바꾼다(접기 `_fold`도 합집합). 대상 노트를 읽지 못하면 그대로 둔다(적용 때 같은 이유로 OpError). pending에 합친 값이 저장되므로 다시 적용해도 같다.
  - 같은 원인의 다른 곳: 관찰 update도 지금은 `sessions`를 통째로 바꾼다 → 같은 규칙으로 고친다.
  - 불변식: **추출이 노트의 `sessions`에서 세션 id를 빼지 않는다. 스크립트는 LLM이 밝히지 않은 세션을 넣지 않는다.**

- [ ] **Step 1: 실패하는 테스트**

```python
def test_answered_questions(tmp_path)   # open 1·answered 2(다른 kind 1) → kinds로 거른 1개와 answer
@pytest.mark.parametrize("files,expected", [
    ({"base/index.md": "# 단기기억\n", "base/index 2.md": "# 단기기억\n"}, [("base/index 2.md", "사본")]),
    ({"base/a.md": NOTE("X"), "base/a 2.md": NOTE("X")}, [("base/a 2.md", "사본")]),
    ({"base/a.md": NOTE("X"), "base/a 2.md": NOTE("Y")}, [("base/a 2.md", "의심")]),
    ({"base/a.md": NOTE("X"), "base/a 2.md": "메모\n"}, [("base/a 2.md", "사본")]),
])
def test_find_conflicts_idless_md_table(tmp_path, files, expected)
def test_correction_accepts_sessions(store)          # create·update 모두 sessions 허용, 다른 일반 type은 여전히 거부
@pytest.mark.parametrize("type_,current,given,expected", [
    ("correction", ["s1"], ["s2"], ["s1", "s2"]), ("correction", None, ["s2"], ["s2"]),
    ("observation", ["s1", "s2"], ["s2"], ["s1", "s2"]), ("correction", ["s1"], None, None)])
def test_prepare_update_sessions_union(type_, current, given, expected)   # None은 sessions 키 없음
def test_prepare_warns_correction_without_sessions()
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 전체 통과
- [ ] **Step 5: Commit** — `feat: 답한 질문 읽기, id 없는 .md 사본 판정, 교정의 근거 세션`

---

### Task 2: 집계 도구 (`facts.py`)

**Files:**
- Create: `src/sb/curate/facts.py`, `tests/curate_util.py`
- Test: `tests/test_curate_facts.py`

**Interfaces (Produces):**
- `@dataclass Usage: last: Dict[str, datetime]; events: Dict[str, List[Tuple[datetime, str]]]` (`last`는 read·applied·marked 중 가장 최근, `events`는 applied·marked만)
- `read_usage(cfg) -> Usage`: `usage/*.jsonl`(숨김 제외, 충돌 사본 포함) 전부를 읽어 `(ts, id, event)`가 같은 줄은 한 번만 센다. 줄바꿈으로 끝나지 않은 마지막 조각과 깨진 줄은 건너뛴다. ts에 시간대가 없으면 그 기기 시간대로 본다.
- `usage_score(u: Usage, note_id, since: datetime) -> int`: `since` 뒤의 applied 1점, marked 3점.
- `real_sessions(brain_root) -> Set[str]`: `inbox/*.jsonl`과 `archive/inbox/*.jsonl` 이름의 세션 id(`<sid>.<n>.jsonl`은 `<sid>`).
- `@dataclass ObsScore: score: int; sessions: Set[str]; days: Set[str]`
- `observation_score(obs: List[Note], real: Set[str]) -> ObsScore` (D19):
  - 관찰 하나의 점수는 `weight`(1–3, 없거나 범위 밖이면 1) × (`explicit`이면 2).
  - 실제 세션(`sessions` ∩ `real`)이 겹치는 관찰은 같은 세션의 반복이므로 묶어서 가장 큰 점수 하나만 센다. 실제 세션이 없는 관찰은 저마다 하나로 센다.
  - `sessions`는 실제 세션 id만, `days`는 실제 세션이 있는 관찰의 `created` 날짜(추출한 날, 세션 날짜와 하루 차이일 수 있어 적게 센다).
- `activity(note, usage, exclusions) -> datetime`: `created`·`modified`·마지막 사용·그 노트의 제외 `at`(보관·lint 단계) 중 가장 최근. 제외를 넣는 것은 "미사용 보관 제외 → 다음 날 다시 보관"을 막으려는 것이다.
- `last_tier_move(store, note_id) -> Optional[datetime]`: `archive/versions/<id>/`의 `action == "move_tier"` 사본 중 가장 최근 `saved_at`. 승급 제외(2b가 `move_tier`로 되돌림)·버튼 강등 모두 여기 남는다.
- `real_note_sessions(note, real) -> Set[str]`: 노트(관찰·교정)의 `sessions` ∩ `real`. 필드가 없으면 빈 집합(옛 교정·제외에서 나온 노트, 결정 4).
- `sessions_at(store, version) -> Set[str]`: 고치기 전 사본 내용의 frontmatter `sessions`(승급 제외 뒤 "새 근거"를 세는 데 씀).
- `exclusion_index(cfg) -> Dict[str, List[dict]]`: `active_exclusions(cfg)`를 note_id별로.
- `journal_last_date(note) -> Optional[str]`: 작업 일지 본문의 `### YYYY-MM-DD` 중 가장 늦은 날(D73 "새 일지"). 없으면 None.
- 노트 읽기: `store.ids`의 정본만, `store.get`이 실패하면(깨진 frontmatter) 건너뛰고 로그. `archive/` 안 노트는 "보관됨"으로 따로 둔다.

- [ ] **Step 1: 실패하는 테스트**

```python
def test_usage_dedup_across_files(tmp_path)   # 같은 줄이 두 기기 파일·한 파일에 두 번 → 한 번
def test_usage_skips_partial_and_broken(tmp_path)
@pytest.mark.parametrize("events,since,expected", [
    ([("applied", -10), ("marked", -5)], -30, 4), ([("applied", -100)], -90, 0), ([("read", -1)], -30, 0)])
def test_usage_score(...)
def test_real_sessions(tmp_path)              # inbox/a.jsonl, archive/inbox/b.jsonl, b.2.jsonl → {a, b}
@pytest.mark.parametrize("obs,expected", [
    # (weight, explicit, sessions, created) 목록 → (점수, 세션 수, 날 수)
    ([(2, False, ["s1"], "d1"), (2, False, ["s2"], "d2"), (2, False, ["s3"], "d3")], (6, 3, 3)),
    ([(3, False, ["s1"], "d1"), (3, False, ["s1"], "d1")], (3, 1, 1)),           # 같은 세션 반복은 1건
    ([(1, True, ["s1"], "d1"), (2, False, ["s2"], "d2")], (4, 2, 2)),           # explicit 2배
    ([(3, False, [], "d1"), (3, False, ["s2"], "d2")], (6, 1, 1)),              # sessions 없음: 점수만
    ([(3, False, ["지어냄"], "d1"), (3, False, ["s2"], "d2")], (6, 1, 1)),       # 없는 세션: 세지 않음
])
def test_observation_score_table(obs, expected)
def test_activity_includes_exclusion(tmp_path)
def test_last_tier_move(tmp_path)             # move_tier 두 번 → 나중 saved_at
def test_journal_last_date()
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 정리 집계 도구 (usage·세션·관찰 점수)`

---

### Task 3: 계획 저장과 멱등 적용 (`journal.py`)

**Files:**
- Create: `src/sb/curate/journal.py`
- Test: `tests/test_curate_journal.py`

**Interfaces (Produces):**
- `@dataclass Journal: date: str; done: List[str]; pending: Optional[dict]`, `read_journal(cfg, today) -> Journal`(없으면 빈 것, 깨졌으면 `StateError` — 추측하지 않고 단계 실패), `write_journal(cfg, j)`.
- `Plan`: 단계가 만드는 계획. `add_create(op_dict, reason)`(id는 `store.reserve_id()`), `add_update(op_dict, reason)`, `add_archive(id, why, reason)`, `add_move(id, to, reason)` — 각각 지금 파일의 sha256을 `before`로 적는다. `add_question(Question)`, `decide(key, value)`, `error(text)`, `note(text)`.
- `begin(ctx, step) -> Optional[StepResult]`: 단계 첫머리. pending이 있으면 먼저 `commit`으로 끝낸다. 그 뒤 `step`이 오늘 `done`이면 `StepResult("ok", "오늘 이미 함")`.
- `save_and_commit(ctx, step, stage, plan) -> List[Tuple[Applied, str]]`: pending 쓰기 → `commit`.
- `commit(ctx, journal, pending)`: "다시 적용 규칙" 표대로 적용 → 보고 → 질문 → decisions → journal(`pending=None`, pending의 날짜가 오늘이면 `done += [step]`). `OpError`는 errors에 남기고 계속, 쓰기 `OSError`면 남은 action을 멈추고 `CurateAborted(done, errors)` — 부르는 쪽 계약에 따라 `commit` 안에서 적용분을 보고에 더해 `report.save()`한 뒤 다시 낸다.
- 로그: action마다 `정리 <step> <do>: <id> <경로>`, 끝에 건수. 거부가 있으면 `ctx.report.note("<단계>: 거부 n건 (로그 참고)")`.

- [ ] **Step 1: 실패하는 테스트**

```python
@pytest.mark.parametrize("do", ["create", "update", "archive", "move_tier"])
def test_commit_fresh(do, store_ctx)             # 적용, 보고 항목 1(version 있음, create만 None), pending None, done에 step
@pytest.mark.parametrize("do", [...같은 4개])
def test_commit_twice_no_writes(do, store_ctx)   # 같은 pending 두 번 → 두 번째는 노트 쓰기 0회, 보고 항목 그대로 1
@pytest.mark.parametrize("do", [...같은 4개])
def test_commit_after_note_written(do, store_ctx)  # 노트만 바뀐 상태(보고 없음)에서 commit → 쓰기 없음, 항목 version == 그때 사본
def test_version_only_saved_then_redo(store_ctx)   # 사본만 있고 노트 그대로 → 다시 함, 같은 내용 사본 둘
def test_op_error_kept(store_ctx)                  # 없는 id archive → errors, 나머지 적용
def test_oserror_aborts_and_reports(store_ctx, monkeypatch)  # 두 번째 쓰기 OSError → CurateAborted, 보고 JSON에 첫 항목, pending 남음
def test_begin_skips_done_today(store_ctx)
def test_begin_finishes_other_steps_pending(store_ctx)  # pending.step이 promote인데 patterns 단계가 시작 → 먼저 끝냄
def test_old_date_pending_not_marked_done_today(store_ctx)
def test_questions_recorded_once(store_ctx)        # 같은 qid 두 번 commit → 질문 파일 하나, asked 그대로
def test_broken_journal_raises(store_ctx)
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 정리 계획 저장과 멱등 적용`

---

### Task 4: 인덱스와 뷰 (`indexes.py`, 9단계)

**Files:**
- Create: `src/sb/curate/indexes.py`
- Modify: `src/sb/curate/__init__.py` (`rebuild_indexes`)
- Test: `tests/test_curate_indexes.py`

**형식:**
- `base/index.md`: 설치기와 같은 머리(`# 단기기억` + "중앙 루틴이 만든다…" 주석). type 묶음(보고와 같은 순서: 관찰·패턴·지식·교정·기각·일지)마다 `## <묶음>` 아래 `- [[제목]] — summary`, 제목순. `base/`와 `projects/`의 보관 안 된 노트.
- `important/index.md`(D72, D81): 설치기와 같은 머리. `## 나에 대한 패턴·교정`(pattern·correction)은 항목마다 `- **[[제목]]**: summary` 다음 줄부터 본문의 "Claude가 적용할 때" 절(없으면 본문)을 `ITEM_CHARS`까지 들여 쓴다. `## 지식`(나머지)은 `- [[제목]] — summary`. `pinned` 먼저, 그다음 제목순.
- 상한 맞추기: 줄 `INDEX_LINES + 20 × len(lines_raised)`, 글자 `INDEX_CHARS`. 넘으면 본문이 긴 항목부터 요약 한 줄로 줄인다("긴 항목을 줄인다", D40·D81). 그래도 넘치면 그대로 쓰고(SessionStart가 잘라 넣고 경고) `fits=False`를 돌려준다. 강등 질문은 7단계가 만든다.
- `topics/<태그>.md`: 태그(`tags`, 소문자로 묶음)마다 그 태그를 가진 보관 안 된 노트 목록. 지금 노트에 없는 태그의 옛 파일은 "(이 태그를 쓰는 노트 없음)" 한 줄로 다시 쓴다(fsio에 지우기가 없고, 지우지 않는 원칙에 맞춤).
- `views/*.base`: 고정 내용 6개(장기기억, 단기기억, 관찰, 패턴, 작업 일지, 보관). `file.inFolder`·`type` 필터와 표 보기.
- 모든 파일은 내용이 다를 때만 쓴다(iCloud 업로드·충돌을 줄이고, 다시 돌아도 같은 결과).
- 쓸 자리에 frontmatter `id`가 있는 파일(사람이 `index`라는 노트를 만듦)이 있으면 덮어쓰지 않고 `ctx.report.note`에 남긴다(공통 파일 변경 2).

**Interfaces (Produces):**
- `render_important(notes, lines_cap, chars_cap) -> Tuple[str, bool]` (글, 상한 안인가)
- `important_fits(notes_after_change, decisions) -> bool`: 승급 전 자리 확인(Task 7)과 강등 질문(Task 5)이 쓴다.
- `write_important(store, cfg, decisions) -> bool`: 처리기(Task 9)도 쓴다.
- `rebuild_indexes(ctx) -> StepResult("ok", "인덱스: 바뀐 파일 n개", {...})`

- [ ] **Step 1: 실패하는 테스트**

```python
def test_base_index_groups_and_skips_archive(tmp_path)
def test_important_index_two_parts(tmp_path)          # 패턴은 "적용할 때" 본문, 지식은 한 줄
def test_important_index_shortens_long_items_first(tmp_path)  # 상한 작게 → 긴 본문 항목부터 한 줄, fits True
def test_important_index_reports_overflow(tmp_path)   # 줄여도 넘침 → fits False, 파일은 씀
def test_lines_raised(tmp_path)                       # lines_raised 2개 → 줄 상한 +40
def test_chars_cap_matches_session_start()            # INDEX_CHARS + 안내 + 머리 + 1500 == CONTEXT_LIMIT
def test_topics_and_stale_topic(tmp_path)
def test_rebuild_writes_only_changed(tmp_path, monkeypatch)  # 두 번째 rebuild → 쓰기 0회
def test_never_overwrites_note(tmp_path)              # base/index.md에 id 있는 노트 → 그대로, report.note
def test_session_start_reads_generated_index(tmp_path)  # 만든 important/index.md를 build_context가 넣음, 9,500자 안
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 인덱스·주제 목록·뷰 재생성`

---

### Task 5: 사용 기록 집계와 보관 (`archive.py`, 7단계)

**Files:**
- Create: `src/sb/curate/archive.py`
- Modify: `src/sb/curate/__init__.py` (`usage_and_archive`)
- Test: `tests/test_curate_archive.py`

**흐름:** `begin(ctx, "usage_archive")` 뒤
1. **버튼 답 다시 확인:** `answered_questions(cfg, QUESTION_KINDS)` 중 qid가 `decisions.applied`에 없는 것 → `answers.apply_effect`(Task 9)를 다시 부른다. 효과가 멱등이라 끝까지 된 것은 그대로 지나간다. 로그 `버튼 답 마저 적용: <qid>`. (lock 안이고 LLM이 없어 루틴에서 바로 한다. journal을 거치지 않는다: 처리기와 같은 경로를 써야 결과가 같다.)
2. **보관 규칙**(D73, `base/`·`projects/`의 보관 안 된 노트, `pinned`는 뺌) → `plan.add_archive(id, "미사용", 이유)`:
   - 일반 노트·교정·기각·패턴: `activity`가 `UNUSED_DAYS`보다 오래됨.
   - 관찰: 보관 안 된 패턴의 `evidence`·`counter_evidence`에 없고, `activity`(그 관찰을 근거로 쓰던 패턴이 보관됐으면 그 `archived_at`도 넣음)가 `OBSERVATION_DAYS`보다 오래됨.
   - 작업 일지: `journal_last_date`(없으면 `modified`)가 `PROJECT_DAYS`보다 오래됨. (D73의 "Claude 판단"은 날짜 제목으로 스크립트가 판정한다. 일지 형식이 2a 프롬프트로 정해져 있다.)
3. **대체 보관**: 보관 안 된 노트의 `supersedes`가 가리키는 보관 안 된 노트 → `plan.add_archive(id, "대체", "<노트>가 대체함")`. 계층 무관(설계 "어느 계층이든").
4. **강등 질문**(D40, `important/`의 `pinned` 아닌 노트):
   - 90일 미사용(`activity`가 `UNUSED_DAYS`보다 오래됨, `keep`이 `KEEP_DAYS` 안이면 뺌) → `demote` 질문(`why: "unused"`, 선택지 내리기·유지).
   - 인덱스가 상한을 넘음(`important_fits` False) → 사용 점수가 낮고 오래 안 쓴 것부터, 빼면 상한 안에 들 때까지 `demote` 질문(`why: "full"`, 선택지 내리기·유지, 줄 상한 때문일 때만 상한 늘리기).
   - 같은 노트의 열린 `demote` 질문이 있으면 만들지 않는다. 한 실행 `MAX_DEMOTE_QUESTIONS`개까지.
5. `save_and_commit(ctx, "usage_archive", "archive", plan)`. 보고 단계는 `archive`(보고 "정리" 절의 "보관").
- 결과: `StepResult("ok", "보관 a · 대체 b · 강등 질문 c", {...})`.

- [ ] **Step 1: 실패하는 테스트**

```python
@pytest.mark.parametrize("type_,days,pinned,expected", [
    ("lesson", 91, False, True), ("lesson", 89, False, False), ("lesson", 91, True, False),
    ("pattern", 91, False, True), ("observation", 91, False, False), ("observation", 366, False, True),
    ("project", 91, False, True)])
def test_archive_rule_table(...)                 # 날짜는 created·modified·usage 중 가장 최근으로
def test_observation_in_pattern_kept(ctx)        # 366일이어도 패턴 근거면 보관 안 함
def test_observation_after_pattern_archived(ctx) # 패턴이 100일 전 보관 → 관찰 보관 안 함 (365일 시계가 그때부터)
def test_project_uses_last_journal_date(ctx)     # modified 최근이어도 마지막 일지 91일 전 → 보관
def test_recent_read_keeps(ctx)                  # read 이벤트 10일 전 → 보관 안 함
def test_archive_exclusion_not_reapplied(ctx)    # 보관 제외(2b 줄) 다음 날 → 다시 보관 안 함
def test_supersedes_archives(ctx)
def test_demote_questions_unused_and_keep(ctx)   # 미사용 important → 질문, keep 30일 전 → 질문 없음
def test_demote_questions_when_full(ctx)         # 상한 작게 → 점수 낮은 것부터, 열린 질문 있으면 안 만듦
def test_report_items_have_version(ctx)          # 보관 항목 version 있음 → sb.exclude.exclude_item으로 되돌려짐
def test_recheck_answered_question(ctx)          # answered인데 applied에 없음 → 효과 적용, applied에 qid
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 사용 기록 집계, 단기기억 보관, 강등 질문`

---

### Task 6: 패턴 갱신 (`patterns.py`, 6단계)

**Files:**
- Create: `src/sb/curate/patterns.py`, `src/sb/prompts/curate_patterns.md`
- Modify: `src/sb/curate/__init__.py` (`update_patterns`)
- Test: `tests/test_curate_patterns.py`

**프롬프트 입력:**
- 근거로 쓰이지 않은 관찰(보관 안 됨, 어느 패턴의 `evidence`·`counter_evidence`에도 없음): id, created, kind, weight, explicit, 실제 세션 수, summary. 최근 것부터 `PROMPT_CHARS` 안에서. "새"(오늘 추출분)를 표시한다.
- 보관 안 된 패턴: id, 제목, summary, kind, 근거 수·점수, 반증 수. `revise`에 있는 패턴은 "반증을 반영해 다시 쓰기"로 표시하고 반증 관찰 id를 준다.
- 사용자가 뺀 것: `active_exclusions` 중 stage `patterns`의 title·reason.
- 노트는 Read·Grep으로 읽게 한다(경로 안내).
- 패턴 본문 형식: `## 패턴`, `## Claude가 적용할 때`, `## 예외`(장기 인덱스가 "적용할 때" 절을 쓴다).

**응답 스키마:**
```python
RESPONSE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["new", "updates"], "properties": {
  "new": {"type": "array", "items": {"type": "object", "additionalProperties": False,
      "required": ["title", "summary", "kind", "body", "evidence", "reason"],
      "properties": {"title": STR, "summary": STR, "kind": STR, "body": STR, "evidence": IDS,
                     "tags": IDS, "keywords": IDS, "reason": STR}}},
  "updates": {"type": "array", "items": {"type": "object", "additionalProperties": False,
      "required": ["id", "add_evidence", "add_counter", "summary", "body", "reason"],
      "properties": {"id": STR, "add_evidence": IDS, "add_counter": IDS,
                     "summary": NULLABLE_STR, "body": NULLABLE_STR, "reason": STR}}}}}
```

**검사(스크립트):**
- 근거·반증 id는 보관 안 된 관찰이어야 한다. 아니면 그 id만 빼고 errors.
- 새 패턴: `observation_score(근거)`가 `PATTERN_SCORE` 이상이고 실제 세션이 `PATTERN_SESSIONS` 이상이어야 만든다. 아니면 거부("문턱 미달 n점·m세션").
- 제외된 패턴(stage `patterns`, action create)의 근거였던 관찰을 쓰는 새 패턴은, 그 제외 `at` 뒤에 만든 관찰이 근거에 하나 이상 있어야 한다("새 근거가 쌓였을 때만", D76).
- create op: `type: pattern`, meta `kind`·`evidence`·`confidence`(= 근거 점수, 스크립트가 계산)·`tags`·`keywords`. update op: meta `evidence`·`counter_evidence`(기존 ∪ 추가, 순서 유지)·`confidence`, 그리고 summary·body(없으면 그대로). `revise`인 패턴을 고쳤으면 `plan.decide("revise_done", id)`.
- 반증 질문: 업데이트 뒤 패턴마다 `counter_ack`에 없는 반증 관찰의 점수 합이 `COUNTER_ASK` 이상이고 그 패턴의 열린 `counter_evidence` 질문이 없으면 질문(선택지 유지·고쳐 쓰기·보관).
- `save_and_commit(ctx, "patterns", "patterns", plan)`.
- 관찰의 `supports` 필드는 쓰지 않는다. "어느 패턴의 근거인가"는 패턴의 `evidence`로 계산한다(관찰을 매번 고치지 않음, YAGNI).
- 관찰이 하나도 없으면 LLM을 부르지 않는다: `StepResult("ok", "새 관찰 없음")`. 패턴이 없고 근거로 쓰이지 않은 관찰의 점수 합이 `PATTERN_SCORE` 미만이어도 부르지 않는다.

- [ ] **Step 1: 실패하는 테스트** (가짜 `ctx.llm`)

```python
def test_creates_pattern_over_threshold(ctx)     # 관찰 3(weight 2, 세션 셋) → 패턴, evidence·confidence, 보고 patterns/create
@pytest.mark.parametrize("evidence,ok", [
    (["o1", "o2", "o3"], True), (["o1"], False), (["o1", "o1b"], False),   # o1b는 o1과 같은 세션
    (["o1", "지어낸"], False)])
def test_threshold_table(ctx, evidence, ok)
def test_update_adds_evidence_and_counter(ctx)   # update → 합집합, version 있음
def test_counter_question_once(ctx)              # 반증 점수 3 → 질문 1, 다음 실행 → 열린 질문 있어 안 만듦
def test_counter_ack_not_counted(ctx)
def test_revise_cleared_after_rewrite(ctx)
def test_excluded_pattern_needs_new_obs(ctx)
def test_no_llm_without_observations(ctx)
def test_prompt_lists_unattached_only(ctx)
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 관찰로 패턴 갱신 (D19, D60)`

---

### Task 7: 장기 승급 (`promote.py`, 8단계)

**Files:**
- Create: `src/sb/curate/promote.py`, `src/sb/prompts/curate_promote.md`
- Modify: `src/sb/curate/__init__.py` (`promote`)
- Test: `tests/test_curate_promote.py`

**후보(스크립트, `base/`의 보관 안 된 노트):** 점수는 `since = max(90일 전, 마지막 계층 이동, skip 날)` 뒤만 센다(승급 제외·버튼 강등·"올리지 않음" 뒤 새 근거만, D76). 교정의 세션은 시각이 없으므로, 마지막 계층 이동 사본(또는 skip 때 적어 둔 세션)에 없던 세션만 "새 세션"으로 센다.

| 종류 | 문턱 |
| --- | --- |
| 패턴 | 근거 관찰(그중 `since` 뒤에 만든 것) 점수 ≥ 12, 날 ≥ 3, `counter_ack`에 없는 반증 중 최근 `COUNTER_RECENT_DAYS` 안에 만든 것이 없음 |
| 교정 | 실제로 있는 근거 세션(`sessions` ∩ 실제 세션)이 2개 이상("같은 교정이 다른 세션에서 한 번 더", 결정 4). 승급 제외·강등·skip 뒤에는 그때 없던 세션이 2개 이상. `sessions`가 없는 옛 교정은 세션 0개로 센다: 다시 나와 추출이 고칠 때부터 세션이 쌓인다(그동안은 `marked`로만 후보) |
| 일반 노트(fact·howto·lesson·principle·reference)·기각 | 사용 점수 ≥ 3 |
| 어느 종류든 | `since` 뒤에 `marked`가 있으면 문턱 없이 후보("이거 중요해") |
| 관찰·작업 일지 | 후보 아님 |

**흐름:**
1. 후보를 점수순으로 `PROMOTE_CANDIDATES`개. 없으면 LLM을 부르지 않는다.
2. LLM: 후보마다 노트 경로·종류·점수 근거를 주고 Read로 읽게 한다. 사용자가 뺀 것(stage `promote`) 예시. 응답 `{"decisions": [{"id", "promote": bool, "reason"}]}`. reason이 보고에 그대로 들어간다(D74).
3. 검사: 후보 밖 id·중복 id는 거부. `promote: true`를 점수순으로 `PROMOTE_PER_DAY`(오늘 보고에 이미 있는 promote 항목 수를 뺀 만큼)까지.
4. 자리 확인: 올린 것을 차례로 더한 장기 인덱스가 `important_fits`이면 `plan.add_move(id, "important", reason)`. 아니면 올리지 않고, 그 노트의 열린 `promote_full` 질문이 없으면 질문을 만든다(`MAX_FULL_QUESTIONS`까지). 내릴 후보 Y는 `pinned`가 아니고 사용 점수가 낮고 오래 안 쓴 장기 노트 하나, 질문 "X를 올리려면 Y를 내릴까요?"(선택지 바꾸기·올리지 않음, payload `{x, y, x_title, y_title, reason}`).
5. `save_and_commit(ctx, "promote", "promote", plan)`.

- [ ] **Step 1: 실패하는 테스트**

```python
@pytest.mark.parametrize("case,candidate", [
    ("lesson score 3", True), ("lesson score 2", False), ("lesson marked once", True),
    ("pattern 12점 3일", True), ("pattern 12점 2일", False), ("pattern 최근 반증", False),
    ("pattern 반증 ack", True), ("correction 실제 세션 2", True), ("correction 세션 1", False),
    ("correction 지어낸 세션 포함 2", False), ("correction sessions 없음", False), ("observation", False), ("project", False)])
def test_candidate_table(ctx, case, candidate)
def test_excluded_promotion_counts_after_move(ctx)  # 승급 → 제외(move_tier 되돌림) → 그 전 점수는 안 셈
def test_skip_counts_after(ctx)
def test_correction_new_sessions_after_exclusion(ctx)  # 승급 제외 뒤 → 새 세션 1개면 후보 아님, 2개면 후보
def test_llm_decides_and_reports_reason(ctx)        # promote true만 important/로, 보고 reason == LLM reason
def test_per_day_cap(ctx)                           # 12건 true → 10건만
def test_full_asks_question_and_does_not_move(ctx)  # 상한 작게 → 옮기지 않음, promote_full 질문 1, Y는 점수 낮은 것
def test_rejects_unknown_ids(ctx)
def test_no_llm_without_candidates(ctx)
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 장기 승급 (D74, D81)`

---

### Task 8: lint (`lint.py`, 10단계, 주 1회)

7일 주기는 루틴(`_lint_due`, `state/last-lint.json`)이 본다. 2c는 불렸을 때 한 번 한다.

**Files:**
- Create: `src/sb/curate/lint.py`, `src/sb/prompts/curate_lint.md`
- Modify: `src/sb/curate/__init__.py` (`lint`)
- Test: `tests/test_curate_lint.py`

**규칙 점검(스크립트, 보고만 또는 확실한 것만 고침):**
- 깨진 wikilink: 본문의 `[[이름]]`(별칭·`#` 앞부분) 중 vault에 없는 이름. → LLM 후보로 넘긴다.
- 고아 노트: 어떤 노트도 링크하지 않고 어떤 패턴의 근거도 아닌 일반 노트·패턴 → 보고에만(`report.note`에 건수와 앞 5개).
- 겹치는 파일 이름: 생성 파일(`index`·`topics/`·`reports/`)을 뺀 같은 이름 → 보고에만.
- 폴더와 `tier`가 다른 노트, `archive/` 안인데 `archived_reason`이 없는 노트(받아들이는 한계 1) → 보고에만. `tier`·`archived_*`는 스크립트 전용 필드라 update op로 고치지 않는다(필요해지면 NoteStore 변경을 매니저에게 묻는다).
- 합친 중복 누적 건수: `archived_reason: 대체`인 보관 노트 수를 `report.note("lint: 이번 합침 n건, 누적 m건")`(D34 "합친 중복이 계속 늘면 임베딩"의 근거).

**LLM 후보:**
- 중복·모순 후보 쌍: 지난 lint 뒤 만들거나 고친 노트 × 같은 type 묶음에서 태그·keywords·제목 낱말이 겹치는 노트(D34 "그날 새로 들어온 노트만"), 그리고 충돌 사본 의심(`store.copy_kinds`가 SUSPECT인 쌍)을 `LINT_PAIRS`쌍까지. 관찰·작업 일지는 뺀다(관찰은 패턴이 묶고, 일지는 프로젝트마다 하나).
- 태그 목록과 개수, 깨진 링크와 비슷한 이름 후보.
- 사용자가 뺀 것(stage `lint`) 예시.
- 응답 `{"merges": [{"keep", "drop", "summary", "body", "reason"}], "contradictions": [{"archive", "keep", "reason"}], "tag_merges": [{"from": [..], "to", "reason"}], "link_fixes": [{"note", "from", "to", "reason"}]}`.

**action(검사 뒤):**
- 합치기 → `add_update(keep: summary·body·supersedes += [drop])` + `add_archive(drop, "대체")`(보고 항목 둘, 2b 계약).
- 모순 → `add_archive(archive, "모순")`.
- 태그 합치기 → 그 태그를 가진 노트마다 `add_update(tags 바꿈)`, `LINT_TAG_NOTES`까지.
- 링크 고치기 → `to`가 실제 이름일 때만 그 노트 본문의 `[[from]]`·`[[from|`을 바꾼 `add_update`.
- 거부: 없는 id, keep == drop, 보관된 노트, 쌍 후보 밖, 그리고 lint 제외(2b 줄)가 있고 그 뒤 `modified`가 바뀌지 않은 노트(D76).
- 한 노트를 두 action이 고치면 처음 것만 두고 나머지는 거부(같은 노트 update 둘은 `before`가 어긋난다).
- `save_and_commit(ctx, "lint", "lint", plan)`.

- [ ] **Step 1: 실패하는 테스트**

```python
def test_broken_links_and_orphans_reported(ctx)
def test_merge_two_items_and_excludable(ctx)    # update+archive(대체), 두 항목 모두 sb.exclude로 되돌려 원래와 같음
def test_contradiction_archives(ctx)
def test_tag_merge_updates_each_note(ctx)
def test_link_fix_only_existing_target(ctx)
@pytest.mark.parametrize("bad", ["unknown id", "keep==drop", "archived", "not a candidate", "excluded unchanged",
                                 "same note twice"])
def test_lint_rejects(ctx, bad)
def test_candidates_only_since_last_lint(ctx)
def test_suspect_copy_pair_offered(ctx)
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 주 1회 lint (D34, D80)`

---

### Task 9: 버튼 답 처리기 (`answers.py`)

**Files:**
- Create: `src/sb/curate/answers.py`
- Modify: `src/sb/curate/__init__.py` (`on_*_answer`)
- Test: `tests/test_curate_answers.py`

**효과(모두 "목표 상태면 건너뜀"):**

| 질문 | 답 | 효과 | 되짚는 한 줄 |
| --- | --- | --- | --- |
| demote | demote | 노트가 `important/`면 `move_tier(id, "base")`, 장기 인덱스 다시 쓰기 | "X를 단기기억으로 내림" / "이미 단기기억" / "노트가 없음" |
| demote | keep | `decisions.keep[id] = 답한 날` | "X를 유지 (90일 동안 다시 묻지 않음)" |
| demote | raise | `lines_raised`에 qid(없으면) | "장기기억 줄 상한을 N줄로 늘림" |
| promote_full | swap | Y가 `important/`면 내림, X가 `base/`이고 보관 안 됐으면 올림, 장기 인덱스 다시 쓰기 | "Y를 내리고 X를 올림" |
| promote_full | skip | `decisions.skip[x] = {답한 날, 그때 X의 sessions}` | "X는 올리지 않음 (새 근거가 쌓이면 다시 후보)" |
| counter_evidence | keep | `counter_ack[p] = 질문 때의 반증 id` | "패턴 P 유지" |
| counter_evidence | revise | `decisions.revise[p] = 답한 날` | "다음 정리 때 P를 반증을 반영해 고쳐 씀" |
| counter_evidence | archive | P가 보관 안 됐으면 `archive(p, "모순")` | "P를 보관함(모순)" |

- 처리기 `on_*_answer(cfg, q, value, now)`: `NoteStore(cfg.brain_root, f"answer-{q.qid}", now)`를 scan하고 효과를 적용한 뒤, 마지막 쓰기로 `decisions.applied[qid] = 오늘`(90일 지난 것 정리). 되짚는 한 줄을 돌려준다.
- `run_id`를 `answer-<qid>`로 고정해 같은 답의 고치기 전 사본 이름이 겹치지 않게 한다(`_save_version`의 seq가 이어짐).
- `apply_effect(cfg, store, q, value, answer_at)`: 처리기와 7단계 다시 확인이 같이 쓴다. "답한 날"은 질문 파일의 `answer.at`이다(다시 적용해도 같은 날).
- 처리기가 바꾼 것은 보고 항목으로 올리지 않는다(결정 1). 결과는 Slack 메시지(`chat.update`의 되짚는 줄)와 로그에 남는다.
- 버튼 강등·바꾸기의 `move_tier`는 고치기 전 사본을 남기므로, 그 노트의 승급 점수는 그 뒤 사용만 센다(Task 2 `last_tier_move`). 다음 날 바로 다시 올라가지 않는다.

- [ ] **Step 1: 실패하는 테스트**

```python
@pytest.mark.parametrize("kind,value", [("demote", "demote"), ("demote", "keep"), ("demote", "raise"),
    ("promote_full", "swap"), ("promote_full", "skip"),
    ("counter_evidence", "keep"), ("counter_evidence", "revise"), ("counter_evidence", "archive")])
def test_effect_table(kind, value, brain)        # 효과 뒤 노트 위치·decisions·장기 인덱스, applied에 qid
@pytest.mark.parametrize("kind,value", [...같은 8개])
def test_effect_twice_same(kind, value, brain)   # 두 번 → 노트·versions 파일 수·decisions 그대로
def test_dispatch_through_messenger(brain)       # dispatch_answer → 처리기 → 되짚는 줄, 두 번째는 "이미 처리됨"
def test_note_gone(brain)                        # 내릴 노트가 이미 보관 → "노트가 없음", 예외 없음
def test_handler_does_not_call_llm(brain, monkeypatch)  # llm.run_json을 부르면 실패하게
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `feat: 강등·반증·자리 부족 버튼 답 처리`

---

### Task 10: 끊김 표 테스트 (D1)

**Files:**
- Create: `tests/test_curate_crash.py`

**방법:** 2a `tests/test_extract_crash.py`와 같다.
- `Crash(BaseException)`, 쓰기 함수(`atomic_write_text`, `append_jsonl`, `move`)를 `sys.modules`의 `sb.*` 모듈 속성까지 바꿔 k번째 쓰기 직전에 끊는다.
- 기준 저장소: 패턴이 될 관찰 셋, 근거가 붙은 패턴 하나(반증 셋), 90일 지난 일반 노트, 365일 지난 관찰, 미사용 장기 노트(강등 질문), 승급 후보 둘(하나는 자리 부족이 되게 상한을 줄임), lint 합치기 쌍·태그 쌍, `supersedes` 하나, `answered`이고 `applied`에 없는 강등 질문 하나.
- 기준 실행: 새 `NoteStore`·`Report`로 `update_patterns` → `usage_and_archive` → `promote` → `rebuild_indexes` → `lint`, 가짜 LLM(같은 입력 → 같은 응답, 부른 횟수를 셈). 쓰기 횟수 N을 센다.
- k = 0…N−1마다 새 임시 brain에서 k번째에 끊고, 새 run_id·같은 날로 다섯 단계를 다시 돈다.
- 견줌(노트 id는 경로 이름표로, run_id·qid의 무작위 꼬리는 뺌):
  - 노트 파일 집합과 내용, 생성 파일(`base/index.md`, `important/index.md`, `topics/`, `views/`)
  - 고치기 전 사본 `(노트, action, path, content)` 집합(같은 내용 사본이 하나 더 있는 것은 허용)
  - 보고 항목 `(stage, action, 노트, type, reason, version 유무)` 목록(중복 없음)
  - 질문 `(kind, payload, status)` 집합(같은 질문이 둘 생기지 않음)
  - `journal.json`의 `done`과 `pending == None`, `decisions.json`
  - LLM 호출: 커밋을 마친 단계의 LLM은 다시 부르지 않는다(단계별 호출 수 합이 기준 + 끊긴 단계 하나 이하)
- 두 번 끊기 (k, j) 몇 개.
- 처리기 표: 8개 (kind, value)마다 처리기 안 k번째 쓰기에서 끊기 → `usage_and_archive`의 다시 확인 → 끊지 않은 결과와 같음.

- [ ] **Step 1: 테스트 작성** — `@pytest.mark.parametrize("k", range(N))`(N은 기준 실행에서 센 값을 상수로 고정하고 기준 실행이 그 값과 같은지도 단언)
- [ ] **Step 2: 실행** — 실패하면 Task 3–9로 돌아가 원인을 고친다
- [ ] **Step 3: Commit** — `test: 정리가 어느 쓰기 지점에서 끊겨도 같은 결과`

---

### Task 11: 가짜 claude로 루틴 한 번, 문서

**Files:**
- Test: `tests/test_curate_step.py` (통합 1개)
- Modify: `docs/notes/stage2-base-carryover.md` (2c 처리 결과)

- [ ] **Step 1: 통합 테스트** — `SB_CLAUDE_BIN`을 `tests/fake_claude.py`로. 2a Task 9와 같은 방식으로 `routine.run(steps=(("patterns", …), ("usage_archive", …), ("promote", …), ("indexes", …), ("lint", …)))`, FileMessenger. 확인: 패턴·승급·보관이 보고 노트의 각 절에 있음, 강등 질문이 outbox에 감, `important/index.md`가 상한 안, `last-run` ok, `last-lint.json` 씀, 가짜 claude argv에 `--json-schema`와 읽기 도구만.
- [ ] **Step 2: 전체 테스트** — `.venv/bin/python -m pytest -q -W error::ResourceWarning` / Expected: all passed
- [ ] **Step 3: 문서** — carryover 문서에 "2c 처리 결과" 표(nit 3, ApplyAborted, D1, 2a·2b 계약).
- [ ] **Step 4: Commit** — `docs: 2c 처리 결과`

---

## 결정 (계획 승인, 매니저 경유 사용자 결정 2026-12-09)

1. **버튼 답 결과 → A.** 보고 항목으로 올리지 않는다. 결과는 Slack 질문 메시지의 되짚는 줄과 로그에 남는다. 고르지 않은 것: 다음 보고의 "강등" 항목(단계·형식이 늘고, 제외 = 방금 누른 버튼 되돌리기라 쓸 일이 적음).
2. **carryover nit 3 → A.** 받는다. `routine.find_conflicts`에서 id 없는 `.md`를 노트가 아닌 파일처럼 본다(공통 파일 변경 3).
3. **2a 리뷰 1-2(보관 세션이 inbox에 되살아남) → GitHub issue #9로 넘김.** 고치지 않는다.
4. **교정 승급 문턱 → B.** 교정 노트에도 `sessions` 필드를 둔다(공통 `notes.py`, 2a `extract.md`·`extract/prompt.py`, 공통 파일 변경 4). 규칙은 관찰과 같다: LLM이 밝힌 근거 세션, 스크립트는 추측해 채우지 않음, 2c는 실제로 있는 세션만 셈. `sessions`가 없는 옛 교정은 세션 0개로 센다(Task 7). 고르지 않은 것: A("다시 고친 사본"으로 어림 — 같은 세션의 다음 날 추출도 "다시 나옴"으로 셈).
5. **D1 방식 → A.** 계획을 먼저 저장하고(write-ahead) 적용하며, 오늘 끝낸 단계를 표시한다. 고르지 않은 것: 매번 노트 상태에서 다시 계산(LLM 단계가 다른 판단을 내고, 보관 직후 끊기면 보고 항목을 잃음).
6. **공통 파일 변경 1–4 승인.** 버전은 올리지 않는다. 계획 밖 공통 변경이 더 필요해지면 DECISION으로 묻는다.

## 이 계획이 정한 것 (설계 "구현 때 정할 것" 중 2c 몫)

| 항목 | 정한 것 |
| --- | --- |
| 정리 상태 형식 | `state/curate/journal.json`(오늘 끝낸 단계, 적용 중인 계획 하나), `state/curate/decisions.json`(버튼 답의 기억) |
| 사용 기록 집계 | 모든 `usage/*.jsonl`을 합쳐 `(ts, id, event)`로 한 번. 따로 저장하지 않고 필요한 단계가 다시 읽는다 |
| 미사용 판정 시각 | created·modified·마지막 사용(read 포함)·그 노트의 제외 중 가장 최근 |
| 작업 일지 보관 | 본문의 마지막 `### YYYY-MM-DD`가 90일 전 |
| 패턴 점수 | weight × (explicit 2배), 실제 세션이 겹치면 가장 큰 것 하나, 세션 수는 실제 세션만, 날은 관찰 `created` 날짜 |
| 승급 점수의 시작 | 90일 전, 마지막 계층 이동, "올리지 않음" 중 가장 늦은 때. 교정은 그때 없던 실제 세션 |
| 교정의 근거 세션 | 관찰과 같은 `sessions`(LLM이 밝힘). 추출 update는 기존 값에 더함. 없는 옛 교정은 0개 |
| 장기 인덱스 상한 | 180줄(현재 상태 몫 20줄), 글자는 SessionStart 상수에서 계산(현재 상태 몫 1,500자). 넘으면 긴 항목부터 한 줄로 |
| 패턴 본문 | `## 패턴`, `## Claude가 적용할 때`, `## 예외`. 장기 인덱스는 "적용할 때"를 넣는다 |
| 주제 목록·뷰 | `topics/<태그>.md`, `views/*.base` 6개. 바뀐 파일만 씀 |
| 질문 | 강등(미사용·자리), 자리 부족(바꾸기), 반증(유지·고쳐 쓰기·보관). 같은 노트의 열린 질문이 있으면 새로 만들지 않음 |
| 프롬프트 | `src/sb/prompts/curate_patterns.md`·`curate_promote.md`·`curate_lint.md` 초안. 판단 기준은 노트가 쌓인 뒤 맞춘다 |

## 리뷰 1에서 고친 것 (사용자 결정 A1, 2026-12-09)

| 묶음 | 원인(구조) | 고친 곳 | 고정한 테스트 |
| --- | --- | --- | --- |
| X (#2·#7·#8) | "읽을 수 없는 노트"의 판정이 곳마다 다른 except 튜플로 흩어져 있었고, 질문 다시 확인에는 실패의 단위(질문 하나)를 가르는 경계가 없었다 | `facts.read_note`·`note_text`가 curate가 노트를 읽는 유일한 길이다(NoteStore `_load`와 같은 판정: 없음·중복·읽기·디코딩·frontmatter 실패 → 그 노트의 `OpError`). 부르는 쪽은 `OpError`만 항목 오류로 잡는다. `recheck_answers`는 질문마다 경계를 둔다. "올리지 않음"은 질문 때 적어 둔 `x_sessions`를 쓴다. 인덱스 자리의 읽지 못한 파일은 노트일 수 있어 덮어쓰지 않는다 | `tests/test_curate_review1.py` 묶음 X 표 |
| #3 | 두 노트 효과가 대가(Y 내림·drop 보관)를 목표(X 올림·keep 고침)보다 먼저, 또는 따로 적용했다 | 바꾸기는 X를 읽어 전제를 확인하고 먼저 올린 뒤에만 Y를 내린다. 계획 action에 `group`을 두어 합치기의 keep 고침이 실패하면 drop을 보관하지 않는다 | 같은 파일 #3 |
| #4·#6 | 후보 풀이 계획 전 스냅샷에서 계산되고 계획 안에서 이미 정한 것을 뒤 선택이 몰랐다 | `Plan.claimed`(노트 id → 옮김·보관·고침·근거·질문)와 `Plan.free()`. 승급의 내릴 후보, 강등 질문, 대체·미사용 보관, lint 판단, 패턴 근거가 모두 이것을 본다. 관찰 하나는 같은 종류(작업 방식·성향·의사결정 방식) 안에서 패턴 하나의 근거·반증만 된다. 종류가 다르면 여러 패턴의 근거가 될 수 있다(사용자 결정 2026-12-09, 판정 단위 (관찰, 종류)). 종류를 모르는 옛 패턴은 모든 종류를 차지한다 | 같은 파일 #4·#6 |
| #5 | 자동 정리가 건드리면 안 되는 노트(pinned) 규칙이 단계마다 따로 있었다 | `facts.protected(note)` 하나를 보관(미사용·대체)·강등 질문·자리 부족 내릴 후보·lint 합치기 drop·모순 보관이 모두 쓴다 | 같은 파일 #5 표 |

## 리뷰 1에서 넘긴 것

- #1 `curate/journal.py` 다시 적용의 update "이미 됨" 판정: 끊긴 뒤 다시 적용하기 전에 노트가 다른 이유로(사람·다른 기기) 바뀌면 해시가 달라 "됨"으로 보고 정리 변경 하나를 잃는다. 2a에서 받아들인 한계와 같다(끊김과 같은 노트 수정이 겹칠 때만).
- #9 `curate/linting.py` lint "누적 합침" 수에 7단계 대체 보관(`supersedes`)이 섞인다. 표시만의 문제다.
- #10 `curate/patterns.py` 같은 날 강제 재실행(`--force`) 뒤에 생긴 관찰은 `last`가 그날이라 다음 날 "새 관찰"로 잡히지 않는다. 그 뒤 다른 새 관찰이 오면 함께 프롬프트에 들어간다.

## 리뷰 2에서 고친 것 (사용자 결정, 2026-12-09)

| 지적 | 원인(구조) | 고친 곳 | 고정한 테스트 |
| --- | --- | --- | --- |
| 같은 Y 반복, 유지한 노트를 Y로 다시 물음 | 강등 질문과 자리 부족 질문이 "내리자고 물어도 되는 노트"를 서로 다른 규칙으로 골랐다 | `curate/demotion.DownGate` 하나: 보호, 이번 계획이 정한 노트, 유지 결정(KEEP_DAYS 90일 안), 열린 질문(demote의 note_id, promote_full의 x·y). 열린 질문 전체에서 노트 하나는 많아야 한 번 내릴 후보다 | `tests/test_curate_review2.py` (경로 × 조건 표, 여러 날 바꾸기 → 수 그대로) |
| 읽지 못한 노트 오류에 원인이 없음 | 문구가 예외 이름만 적었다 | `facts._unreadable`이 `{type}: {e}`를 적는다(NoteStore._load와 같은 모양) | 같은 파일 |

## 리뷰에서 넘긴 것 / 리뷰 2

- `curate/linting.py` 모순: 남긴(keep) 노트를 claim하므로 같은 lint의 태그 합치기·링크 고치기가 그 노트를 건드리지 못하고 거부된다. 다음 주 lint가 다시 한다.
- `curate/indexes.py` 읽지 못한 생성 파일(index 등)을 노트일 수 있다고 보고 다시 쓰지 않는다. 인덱스 파일이 깨진 드문 경우이고, 사용자가 그 파일을 지우면 다음 정리가 다시 만든다.
- (남은 틈) 열린 자리 부족 질문의 Y가 다른 길(사용자가 손으로 옮김, lint 합치기로 보관)로 장기기억에서 빠진 뒤 "바꾸기"로 답하면 X만 올라 장기기억이 하나 늘 수 있다. 상한을 넘으면 다음 7단계의 강등 질문이 되잡는다.

## 리뷰 3에서 고친 것 (사용자 결정, 2026-12-09)

| 지적 | 원인(구조) | 고친 곳 | 고정한 테스트 |
| --- | --- | --- | --- |
| 한 번도 근거가 안 된 오래된 관찰이 프롬프트 밖으로 밀려남 | 종류별 공유를 허락한 뒤 프롬프트 관찰 목록이 거의 모든 관찰을 최신순으로만 담았다 | `patterns._View.unattached`: 어느 패턴의 근거도 아닌 관찰 먼저(최신순), 그다음 일부 종류에만 쓰인 관찰(최신순) | `tests/test_curate_review3.py` (관찰 340개 × 쓰임 상태 × 나이) |
| 자리가 나서 X가 먼저 오른 뒤 "바꾸기"로 답하면 Y가 이유 없이 내려감 | 바꾸기 효과가 "X가 important에 있음"을 "X를 올림"과 같게 봤다 | Y는 X를 **이 답으로** 올렸을 때만 내린다. 판정은 X의 move_tier 사본의 run_id가 `answer-<qid>`인가(끊긴 뒤 다시 불려도 멱등). 자리 있음 경로는 열린 질문의 X라도 대가 없이 올리고 보고에 "열린 자리 부족 질문의 답은 다른 노트를 내리지 않음"을 적는다. 질문은 열린 채 두고, 답하면 "이미 장기기억에 있음(Y는 그대로)"으로 되짚는다 | 같은 파일 (X 상태 4칸 + 자리 있음 경로) |

## 리뷰에서 넘긴 것 / 리뷰 3

매니저 리뷰 3의 nit 4건(내용은 매니저가 병합 뒤 채움).

- `curate/archive.py:121`: 상한 넘침 루프가 사용 점수 순으로 `movable`을 돌아, 강등 질문이 열린 노트(going_down)의 점수가 그 사이 올랐으면 점수가 낮은 다른 노트에 먼저 새 질문을 만든다 → 넘침 하나에 강등 질문 둘. 고친다면 going_down 노트를 루프 전에 빼고 나머지만 돈다.
- `curate/archive.py:108`: going_down 노트를 빠질 자리로 셀 때, 질문 뒤 사용자가 pinned로 바꿨거나 유지 결정이 생긴 노트도 센다 → 그 노트가 안 빠지는 동안 다른 노트를 묻지 않아 상한 넘침이 이어진다. 고친다면 `going_down and not protected and not kept`.
- `curate/patterns.py:186`: D76 "사용자가 뺀 패턴" 검사가 종류를 보지 않아, 다른 종류의 새 패턴이 뺀 패턴과 근거가 겹치면 거부된다(관찰 종류별 공유 결정 뒤 생김). 고친다면 같은 종류의 뺀 패턴과만 비교.
- `curate/facts.py:71`: `_unreadable` 문구에 OSError의 `{e}`가 절대 경로를 다시 넣어 경로가 두 번 나온다(보고·Slack 답에 기기 경로가 보임). 고친다면 OSError는 `e.strerror`.
