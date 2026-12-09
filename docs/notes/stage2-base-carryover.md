# 2-0에서 넘기는 리뷰 지적 (2a·2c 계획서가 받는다)

2-0(`feature/stage2-base`)의 마지막 좁은 리뷰(리뷰 6 수정 커밋 `584790b..f173c6f`, `/code-review high`)에서 나온 지적을 모았다. 사용자가 정한 병합 기준은 "important가 없거나 2a·2b·2c 전용 부분뿐이면 병합하고, 그 지적은 트랙 계획서로 넘긴다"(2026-12-09)였다. 아래 지적은 이 기준에 따라 고치지 않고 병합했다.

2a·2c 계획서는 아래 항목을 Task로 받거나, 고치지 않을 이유를 적는다. 고칠 때는 리뷰 4–6과 같은 원칙을 따른다.
- 지적마다 근본 원인을 찾는다.
- 같은 원인이 다른 곳에도 있는지 찾는다.
- 지켜야 할 불변식을 적고, 그것을 확인하는 표 테스트를 넣는다.

## important — 2a(NoteStore op 적용) 전용

1. **`src/sb/conflicts.py:124` WORKS 충돌 사본(`Conflict_x.md`)은 원본을 읽지 못해도 UNKNOWN이 되지 않는다.**
   - 원인: `original_name()`이 `Conflict_` 이름에 None을 돌려준다. 그래서 원본 `x.md`를 읽지 못하면 사본의 id가 고유해 보이고, 사본이 SUSPECT가 되어 정본(`ids`)에 들어간다.
   - 결과: 2a의 update·archive가 사본을 고친다. 리뷰 6-3의 규칙("원본 id를 알 수 없으면 고치지 않음")이 iCloud 이름에만 적용된다.
   - 재현: `base/b.md`(id X, frontmatter 깨짐) + `base/Conflict_b.md`(id X) → `ids == {X: base/Conflict_b.md}`.
2. **`src/sb/notes.py:547` create의 meta에 값이 빈 `summary`·`type`이 있으면 op 전체를 거부한다.**
   - 오류 문구("summary는 meta가 아니라 최상위에 둔다")도 원인과 맞지 않는다.
   - 원인: `_create_fields`가 `k in op.meta`로 키가 있는지만 본다. 리뷰 6-8 뒤로는 None 값도 meta에 남는다.
   - 고칠 방향: `op.meta.get(k) is not None`일 때만 거부한다.

## nit — 2-0 경로 (급하지 않음, 2a·2c를 하며 같이)

3. **`src/sb/routine.py:155` frontmatter가 없는 `.md` 사본(진짜 iCloud 복제)이 "사본"이 아니라 "의심"으로 보고된다.**
   - `find_conflicts` docstring·계획서와 다르다. 둘 중 하나를 맞춘다.
4. **`src/sb/drive.py:146` `finish`에서 probe-judged 쓰기가 실패해도 PROBE_WAIT 삭제는 성공할 수 있다.**
   - 결과: 디스크가 가득 찬 것 같은 경우 기다림이 0시간부터 다시 시작된다.
   - 고칠 방향: probe-judged를 쓴 뒤에만 PROBE_WAIT를 지운다.
5. **`src/sb/notes.py:213` `project_log_path`에 create는 정리된 stem을, hook은 원래 이름을 넘긴다.**
   - 결과: `sanitize_title`을 두 번 적용한 결과가 한 번 적용한 결과와 다를 수 있다. 예: 80자에서 잘린 뒤 끝에 `.`이 남는 이름. 그러면 hook이 작업 일지를 찾지 못한다.
   - 고칠 방향: 두 곳 모두 원래 project 이름을 넘긴다. 아니면 `sanitize_title`을 두 번 적용해도 결과가 같게 만든다.
6. **`src/sb/notes.py:106` UNKNOWN id가 `duplicates`에 섞인다.**
   - 결과: 오류 문구가 "중복 id"가 된다. 관계없는 `projects/app.md`를 읽지 못하는 동안 `projects/app 2.md` 작업 일지도 고칠 수 없다.
   - 고칠 방향: UNKNOWN은 따로 두고 문구도 따로 쓴다. 작업 일지에 이 규칙을 적용할지도 정한다.
7. **`src/sb/routine.py:617` 진짜 실패 알림이 last-run 쓰기 뒤로 밀린다.**
   - 결과: 저장소가 멈추면 알림이 최대 IO_BUDGET(10초)만큼 늦는다. 받아들이거나, 보고를 쓴 직후에 보낸다.

## 리뷰 2-6에서 넘긴 계약 (2b)

- 루틴의 Slack 보내기(send_text·send_file·ask)는 표준 라이브러리 `urllib`으로 Web API를 부른다. `slack_sdk`는 봇의 Socket Mode에만 쓴다(D89). 계획서 2b 개요와 `sb/messenger/__init__.py` docstring에 적혀 있다.

## 리뷰 3-8에서 넘긴 계약 (2a·2c)

- `NoteStore.apply`는 쓰기에서 OSError가 나면 남은 op를 멈추고 `ApplyAborted(applied, errors)`를 낸다.
- 부르는 쪽은 `e.applied`를 보고에 넣은 뒤 예외를 다시 내서 그 단계를 실패로 만든다.

## 끊겨도 다시 돌리면 같은 결과 (2a·2c, 2026-12-09 사용자 결정 D1)

루틴은 어느 지점에서나 끊길 수 있다. 로그아웃·종료·`kill`을 받으면 python이 그 자리에서 끝나고, 신호를 따로 처리하지 않는다(D91 브랜치에서 신호 처리 코드를 뺌). 끊긴 뒤에는 이렇게 된다.
- `last-run`·보고가 남지 않으므로 그날 정리를 처음부터 다시 한다.
- 남은 클라우드 lock은 TTL 뒤에 넘겨받는다.
- 끊긴 실행의 `claude -p`는 하던 대답을 마칠 때까지 남는다(읽기 도구만 있음). 다음 실행과 잠깐 겹쳐 사용량이 조금 더 들 수 있다.

이미 지켜지는 것은 다음과 같다.
- 노트 파일은 원자적으로 쓴다. 반쯤 쓴 파일은 없다.
- 고치기 전 내용은 `archive/versions/`에 먼저 남긴다.
- 수집함(`inbox/`)은 다 처리한 뒤에야 옮긴다.

2a·2c 계획은 **어느 지점에서 끊겨도 다시 돌리면 같은 결과**여야 한다. 특히 중복 노트가 생기면 안 된다.
- **2a 추출:** 노트를 만든 뒤 `marks.json` 표시를 옮기기 전에 끊기면, 다음 실행이 같은 줄을 다시 읽어 같은 노트를 또 만들 수 있다.
  - 대책 예: create op에 출처(세션 id·줄 범위)를 넣고, 같은 출처의 노트가 있으면 건너뛴다. 또는 표시를 먼저 "진행 중"으로 적는다.
- **2c 정리:** 승급·보관·인덱스 재생성이 반쯤 된 상태에서 다시 돌아도 같은 결과여야 한다(예: 이미 옮긴 노트를 또 옮기지 않음).
- 테스트: 단계 함수 안의 각 쓰기 지점에서 끊은 뒤 다시 돌려, 최종 저장소가 한 번에 돈 것과 같은지 본다.

## 2a 처리 결과 (`feature/stage2a-extract`, 계획서 `docs/plans/2026-12-09-stage2a-extract.md`)

| 지적 | 처리 |
| --- | --- |
| important 1 `conflicts.py:124` | 고침. 사본 모양 파일의 원본 후보(`original_candidates`)를 정한다. iCloud는 원본 이름 하나, WORKS는 같은 폴더의 다른 파일 전부. 후보를 하나라도 읽지 못하면 UNKNOWN. 표 테스트는 `tests/test_notes.py::test_conflict_rules_table`, 무작위 불변식도 같은 규칙으로 바꿈 |
| important 2 `notes.py:547` | 고침. create meta의 None `type`·`summary`는 버린다(최상위 값을 덮지 않고 거부하지 않음). 리뷰 6-8 표 테스트의 create 쪽 기대를 이 불변식에 맞춤 |
| nit 3 `routine.py:155` | 받지 않음. 2a 경로가 아니다(보고 문구). 충돌 사본을 다루는 2c lint가 받는다 |
| nit 4 `drive.py:146` | 받지 않음. 2a 경로가 아니다 |
| nit 5 `notes.py:213` | 고침. `sanitize_title`을 멱등으로(`strip(" .")`, 자른 뒤 `rstrip(" .")`). 작업 일지 경로가 create와 hook에서 같다 |
| nit 6 `notes.py:106` | 받지 않음. 원본 frontmatter가 깨진 동안만 생기고, `problems`에는 바른 문구가 이미 남는다. 틀린 것은 op 오류 문구뿐이다 |
| nit 7 `routine.py:617` | 받지 않음. 2a 경로가 아니다 |
| ApplyAborted 계약 | 지킴. 2a는 op를 하나씩 적용하고(다시 적용 규칙 때문) 같은 계약의 `PendingAborted(ApplyAborted)`를 낸다. `extract`는 적용분을 보고에 넣고 `report.save()` 뒤 다시 낸다 |
| 끊겨도 같은 결과 (D1) | 판단을 `state/extract/marks.json`의 `pending`에 먼저 저장하고 적용한다(사용자 결정 2026-12-09). `tests/test_extract_crash.py`가 모든 쓰기 지점에서 끊고 다시 돌려 견준다 |

### 2a가 2c에 넘기는 계약

- usage를 합칠 때 같은 줄(`ts`·`id`·`event`가 같음)은 한 번으로 센다. 2a는 끊긴 뒤 다시 적용하면 같은 이벤트 줄을 다시 덧붙인다(근거 줄의 `ts`를 써서 줄이 같다). 다른 기기에서 다시 돌면 다른 기기 파일에 들어가므로 파일을 합친 뒤 센다(사용자 결정 2026-12-09).
- 2a가 만드는 관찰 노트의 `sessions`는 LLM이 밝힌 근거 세션 id다. 스크립트는 추측해 채우지 않는다(리뷰 1-1). 제외 기록에서 나온 관찰처럼 근거가 세션 줄이 아니면 `sessions`가 없다. 2c 패턴 생성은 `sessions`가 없는 관찰을 "서로 다른 세션"으로 세지 않는다.
- `state/extract/marks.json`은 2a만 쓴다.

## 2c 처리 결과 (`feature/stage2c-curate`, 계획서 `docs/plans/2026-12-09-stage2c-curate.md`)

| 지적·계약 | 처리 |
| --- | --- |
| nit 3 `routine.py:155` | 고침(2c 결정 2). `find_conflicts`가 frontmatter `id`가 없는 노트 폴더 `.md`(목록 파일·메모)를 노트가 아닌 파일처럼 이름 모양만으로 "사본"이라 한다. 읽지 못한 파일은 노트일 수 있어 "의심"으로 둔다. 표 테스트 `tests/test_routine.py::test_find_conflicts_idless_md_table` |
| ApplyAborted 계약 (리뷰 3-8) | 지킴. 정리 계획 적용 중 쓰기 `OSError`는 `CurateAborted(ApplyAborted)`로 멈추고, 적용분을 보고에 넣고 `report.save()` 뒤 다시 낸다. 계획(pending)은 남아 다음 실행이 이어서 한다 |
| 끊겨도 같은 결과 (D1) | 단계 6·7·8·10은 계획을 `state/curate/journal.json`의 `pending`에 먼저 저장하고 action마다 "이미 됐는가"를 파일로 판정해 적용한다. 9단계(인덱스)는 노트에서 다시 계산하는 순수 함수이고 바뀐 파일만 쓴다. 버튼 답 처리기는 "목표 상태면 건너뜀"이고, 끊겨 `answered`로 남은 답은 다음 루틴 7단계가 마저 한다. `tests/test_curate_crash.py`가 모든 쓰기 지점(기준 53곳)과 처리기 8가지에서 끊고 다시 돌려 견준다 |
| 2a 계약: usage 같은 줄 한 번 | 지킴. `facts.read_usage`가 모든 `usage/*.jsonl`(충돌 사본 포함)을 합친 뒤 `(ts, id, event)`로 한 번씩 센다 |
| 2a 계약: 관찰 `sessions` | 지킴. 실제로 있는 세션(`inbox/`·`archive/inbox/` 파일)만 센다. 지어낸 id·`sessions` 없는 관찰은 서로 다른 세션으로 세지 않는다(점수에는 넣음) |
| 교정 `sessions` (2c 결정 4) | 교정에 `sessions` 필드를 두고(`notes.ALLOWED_FIELDS`), 추출 프롬프트가 교정에도 근거 세션을 넣게 했다. 추출 `update`의 `sessions`는 노트의 지금 값에 더한다(관찰도 같음). `sessions`가 없는 옛 교정은 세션 0개로 센다(그동안은 `marked`로만 승급 후보) |
| 2b 계약: 제외 읽기 | `sb.exclude.active_exclusions(cfg)`로만 읽는다. 미사용 보관·대체 보관·승급·lint 합치기를 제외하면 다음 날 다시 하지 않는다(D76) |
| 2b 계약: 버튼 답 처리기 | `on_demote_answer`·`on_counter_evidence_answer`·`on_promote_full_answer`. LLM을 부르지 않고, 결과는 보고 항목으로 올리지 않는다(2c 결정 1) |
| 2a 리뷰 1-2: 보관 세션이 inbox에 되살아남 | 고치지 않음. GitHub issue #9로 넘김(2c 결정 3) |

### 2c에서 계획과 달라진 것

- 하위 모듈 이름: `promote.py`·`lint.py` 대신 `promotion.py`·`linting.py`. 진입점 함수와 이름이 같으면 하위 모듈을 import할 때 `sb.curate.promote`·`sb.curate.lint` 함수가 모듈로 덮인다(`tests/test_curate_promotion.py::test_entry_points_stay_functions`).
- `journal.json`에 `last`(단계 → 마지막으로 끝낸 날)를 더했다. 패턴 갱신은 지난 정리 뒤 새로 생기거나 고친 관찰이 있을 때만 LLM을 부른다(같은 입력으로 매일 다시 부르지 않음).
- 반증 "고쳐 쓰기"를 마치면 그때의 반증을 확인한 것(`counter_ack`)으로 둔다. 그러지 않으면 고쳐 쓴 다음 날 같은 반증으로 또 묻는다.
- 버튼 답 다시 확인은 최근 30일(`RECHECK_DAYS`) 답만 본다. `applied` 기록(90일)이 지워진 옛 답을 다시 적용해 그 사이 다시 올린 노트를 내리지 않게 한다.
- 빈 정리(바뀐 것 없음)는 보고를 만들지 않는다. lint의 "합침 누적" 줄은 누적이 0건이면 쓰지 않는다.
