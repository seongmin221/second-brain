# Hook 입력 실제 확인 (Task 1)

2026-12-05, MacBook Air · user, Claude Code 2.1.337. `tools/hook-probe/`로 `--settings`에만 probe hook을 붙여 확인했다. `~/.claude/settings.json`은 건드리지 않았다. 가명 처리한 입력은 `tests/fixtures/hooks/`에 있다.

## 비대화형 확인 (`claude -p`)

프롬프트: "확인 시작" 한 줄 → Bash(`echo $CLAUDE_CODE_SESSION_ID`) → Read → 코드 블록이 든 두 문단 답.

| 이벤트 | 입력 키 |
| --- | --- |
| SessionStart | `cwd`, `hook_event_name`, `session_id`, `source`, `transcript_path` |
| UserPromptSubmit | 위 공통 + `permission_mode`, `prompt`, `prompt_id` |
| PostToolUse | 공통 + `duration_ms`, `effort`, `permission_mode`, `prompt_id`, `tool_input`, `tool_name`, `tool_response`, `tool_use_id` |
| Stop | 공통 + `background_tasks`, `effort`, `last_assistant_message`, `permission_mode`, `prompt_id`, `session_crons`, `stop_hook_active` |

- **Stop `last_assistant_message`**: 있고 비어 있지 않았다. 마지막 응답 글 전체(두 문단, 코드 블록, 뒤의 섹션까지)가 그대로 들어 있다.
- **도구 호출 전 글은 빠진다**: transcript에는 Bash 호출 전 `text` 블록 "확인 시작"이 있지만 `last_assistant_message`에는 없다. 마지막 `tool_result` 뒤의 응답 글만 담긴다. (`claude -p`의 출력도 같다.)
- **transcript 시점**: 마지막 `text` 블록의 transcript `timestamp`는 07:15:55.624Z, Stop probe는 07:15:55.702Z(같은 시각대 KST 16:15:55.702)로 약 80ms 뒤였다. timestamp는 메시지 시각이라 파일에 써진 시각을 보장하지 않는다. 공식 문서도 transcript가 늦을 수 있다고 하므로 transcript는 기본 경로로 쓰지 않는다.
- **`CLAUDE_CODE_SESSION_ID`**: 모든 hook 하위 프로세스에서 입력의 `session_id`와 같았다. Bash 도구 안의 값도 같았다(`echo` 결과 = `session_id`). sb-note의 근거(D63)가 성립한다.
- **SessionStart `source`**: 새 세션 `startup`, `claude -p --resume <id>` 때 `resume`, 그 세션에서 `/compact` 때 `resume` 뒤 `compact`. 세션 id는 resume·compact 뒤에도 같다.
- **`/compact`**: `UserPromptSubmit`·`Stop`이 오지 않는다. 슬래시 명령은 사용자 메시지로 수집되지 않는다.
- **Read `tool_response`**: `{"type": "text", "file": {"filePath", "content", "numLines", "startLine", "totalLines"}}`. 사용 기록은 `tool_input.file_path`만 쓴다.

## 대화형 확인 (사용자)

사용자가 `claude --settings ./settings.json`으로 연 세션에서 확인했다 (질문 두 번, `/clear`, 인사 한 번).

- **AskUserQuestion 답 위치**: `tool_response`는 `{"questions": [...], "answers": {...}, "annotations": {}}`다. `answers`는 질문 글 → 고른 label이다. `tool_input`에도 같은 `answers`가 들어 있다. Task 5는 `tool_response.answers`를 먼저 보고, 없으면 `tool_input.answers`를 본다.
  - 하나 고르기: `{"오늘 점심으로 어떤 걸 먹고 싶으세요?": "한식"}`
  - 여러 개 고르기(`multiSelect: true`): 고른 label을 `", "`로 이은 문자열 하나. 예: `"산책, 영화 보기, 독서"`. 목록이 아니다.
  - `annotations`: 이번 확인에서는 비어 있었다. 선택지에 사용자가 덧붙인 메모가 들어가는 자리로 보인다(AskUserQuestion 도구 스키마의 `annotations.notes`). 메모는 사용자의 이유일 수 있으므로 Task 5에서 비어 있지 않으면 `items[].notes`로 함께 적는 것을 권한다.
- **`/clear`**: `SessionStart`가 `source: "clear"`로 오고 `session_id`가 **새 값**이다. 이후 `UserPromptSubmit`·`Stop`과 `CLAUDE_CODE_SESSION_ID`도 새 id다. 그래서 `/clear` 뒤의 대화는 새 수집함 파일에 쌓인다. 앞 세션과 잇는 일은 2단계 추출이 한다 (설계 "이어진 세션").
- **AskUserQuestion이 든 턴의 Stop**: 질문·답 뒤에 쓴 마지막 응답 글만 담긴다. 질문과 답은 `PostToolUse`로 따로 적히므로 빠지는 것이 없다.

## 판정

**A.** `last_assistant_message`가 모든 Stop(비대화형 2번, 대화형 3번)에서 비어 있지 않게 왔다. Task 5는 이 필드만 쓰고 transcript 대안(B)은 만들지 않는다.

- 받아들인 한계: 한 턴에서 도구 호출 **전·사이**에 쓴 글은 빠지고 마지막 응답 글만 적힌다. 결정과 이유는 대개 사용자에게 돌려주는 마지막 답에 있고, 결정 순간은 `sb-note`가 따로 남긴다 (D68).
- 필드가 빈 문자열이면(도구만 쓰고 글 없이 끝난 턴) 적지 않는다.
