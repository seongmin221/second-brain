# Second Brain 2b(Slack) Implementation Plan

> **For agentic workers:** 이 계획은 한 세션에서 Task를 차례로 구현한다(Native, superpowers:executing-plans). Task마다 subagent를 띄우지 않는다. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 루틴의 보고·질문을 Slack으로 보내고, 상주 봇이 보고 스레드의 답장(자유 답장 "3번 제외")과 버튼 답을 받아 반영한다. 연결된 봇이 없을 때 온 답장은 루틴 3단계(`catch_up`)가 마저 반영한다. 실제 Slack 없이 가짜 Slack 클라이언트와 `FileMessenger`로 먼저 만들고, 실제 연결 확인은 사용자 준비 뒤 별도 단계(Task 8)로 둔다.

**Architecture:** 2-0이 만든 자리만 채운다.
- `sb.messenger.slack`: 표준 라이브러리 `urllib`로 Slack Web API를 부르는 `SlackApi`와, 그 위의 `SlackMessenger`(`send_text`·`send_file`·`ask`). 루틴과 봇이 같이 쓴다(D89).
- `sb.exclude`: 제외 답장을 `claude -p`로 해석해 `{번호, 이유}`를 받고(D80), `NoteStore`로 되돌린다(D76). 제외 기록 `state/excluded.jsonl`.
- `sb.bot`: 답장 하나를 처리하는 공통 함수 `process_reply`(👀 → 해석 → 접근 확인 → lock → 반영 → `applied.jsonl` → ✅ → 되짚는 답). 루틴 3단계 `catch_up(ctx)`와 상주 봇 `main`이 이것을 부른다. 봇만 `slack_sdk`(pydeps)의 Socket Mode를 쓴다.

**Tech Stack:** Python 3.9 표준 라이브러리(`urllib.request`, `json`, `subprocess`로 `/usr/bin/security`). 봇의 Socket Mode만 `slack_sdk==3.48.0`(`slack_sdk.socket_mode.builtin.SocketModeClient`, 필수 의존성 없음). 테스트는 pytest, 네트워크 없이 가짜 opener·가짜 Slack·가짜 소켓.

**Spec:** iCloud `Second Brain 설계/Second Brain 설계.md`의 "루틴과 Slack"(특히 "제외 처리", "Slack 봇", "여러 기기 (D86)"), `Second Brain 의사결정.md`의 D31, D75, D76, D80, D86, D87, D88, D89, D91. 2-0 계획서 `docs/plans/2026-12-07-stage2-base.md`의 "2a·2b·2c 개요"의 2b, "트랙별 담당 파일", "2b 시작 전 사용자가 준비할 것", Global Constraints. carryover `docs/notes/stage2-base-carryover.md`의 "리뷰 2-6에서 넘긴 계약 (2b)"과 "끊겨도 다시 돌리면 같은 결과".

## Global Constraints

- 2-0 Global Constraints 전부(3.9 표준 라이브러리, `from __future__ import annotations`, 파일 변경은 `sb.fsio`, 노트 변경은 `NoteStore`로만, `state/`는 루틴과 봇만 씀).
- **D89:** `sb.messenger.slack`과 `sb.exclude`는 표준 라이브러리만 쓴다. `slack_sdk`는 `sb.bot`의 Socket Mode 연결 함수 안에서만 import한다. 그래서 루틴(`catch_up` 포함)은 pydeps 없이 돈다.
- **D79·D80:** 제외 답장 해석의 LLM은 판단만 하고 JSON으로 돌려준다. 노트 변경은 `NoteStore.archive`·`restore`·`move_tier`로만 한다.
- **비밀값:** 토큰은 Keychain에서만 읽고 로그·예외 문구·`repr`에 넣지 않는다. 사용자 답장 글도 로그에 넣지 않는다(D49: 로그에는 id·경로·ts만).
- **로그:** 봇은 `~/.second-brain/logs/bot-<YYYY-MM-DD>.log`, 루틴 안의 `catch_up`은 `ctx.log`.
- **공통 파일은 고치지 않는다.** 바꿔야 하는 것은 아래 "공통 파일 변경 요청"에 모았고, 승인된 것만 고친다.
- 숫자 시작값(운영하며 조정, D9):
  - 봇 점검 주기 `CHECK_INTERVAL = 300`초 (Stop hook 깨우기 간격과 같음)
  - 봇 접근 창 `ACCESS_WINDOW = 2시간` (결정 Q2)
  - `catch_up`이 다시 읽는 보고 `CATCH_UP_DAYS = 14`일
  - 제외 해석 LLM: `sonnet`, `max_turns=3`, `timeout=180`초
  - HTTP 한 번 30초. 429는 `Retry-After`가 30초 이하일 때 한 번만 다시 보낸다.

## Review Focus

1. **같은 답장을 두 번 반영하지 않는다.** 두 기기의 봇이 같은 답장을 받음, 봇과 루틴 `catch_up`이 겹침, 반영 중간에 끊긴 뒤 다시 처리 → 노트·보고·`excluded.jsonl`이 한 번 처리한 것과 같다. Task 4의 끊김 표 테스트가 고정한다.
2. **정해진 사용자·자리의 답장만 처리한다.** 다른 사용자, 봇 자신의 글, 고친 글(`message_changed`), 스레드 밖 글, 다른 채널, 보고가 아닌 스레드 → 무시하고 로그 한 줄. Task 6이 고정한다.
3. **LLM이 틀린 JSON을 돌려줌.** 없는 번호, 이미 제외한 번호, 제외하지 않은 번호의 되돌리기 → 그 번호만 거부하고 되짚는 답에 적는다. 나머지는 반영한다. Task 3이 고정한다.
4. **접근이 안 되거나 lock이 바쁨** → 노트를 바꾸지 않고 👀를 떼고 남긴다(D86). 다음 `catch_up`(또는 다음 연결 때의 봇 훑기)이 처리한다. Task 4가 고정한다.
5. **루틴의 Slack 보내기 실패**(네트워크, 401, 429) → `MessengerError`로 바뀌어 2-0의 기존 처리(로그만, 결과 그대로)를 탄다. 토큰이 문구에 들어가지 않는다. Task 1이 고정한다.

---

## 공통 파일 변경 요청 (계획 승인 때 함께 결정)

| 파일 | 바꿀 것 | 왜 | 대안 |
| --- | --- | --- | --- |
| `src/sb/cli.py` `_bot` (**승인**) | `run`만 받던 것을 `run`·`doctor`로 넓히고 `bot.main(args)`에 하위 명령째 넘긴다(3줄) | 사용자가 Slack을 준비한 뒤 토큰·scope·채널·접근 상태를 한 번에 확인하는 `sb bot doctor`가 필요하다 | 고치지 않고 `sb bot run --doctor`로 둔다(어색하지만 공통 파일 무변경) |
| `src/sb/__init__.py` | `__version__` minor 올림 | 새 state 형식(`state/slack/`, `state/excluded.jsonl`)을 더한다 | **결정: 2b 브랜치에서 올리지 않는다.** 매니저가 병합 때 main에서 올린다 |

고치지 않는 것:
- `config.py`: messenger 모양 검사는 지금도 `type`만 본다. Slack 키(`user`, `channel`)는 `SlackMessenger`와 `sb bot doctor`가 검사한다.
- `install.py`: 설치기는 기존 `messenger` 값을 그대로 이어 쓴다. 사용자가 `config.json`의 `messenger`를 고친 뒤 `sb install`을 다시 돌리면 봇 LaunchAgent가 올라간다(이미 있는 동작). 안내는 `docs/notes/slack-setup.md`.
- `messenger/__init__.py`·`report.py`·`notes.py`·`drive.py`·`lock.py`·`llm.py`: 있는 공개 함수로 충분하다. 되돌리기(undo)의 "제외 표시 지우기"는 `Report` 객체의 항목을 고친 뒤 `write()`로 한다(`report.py`는 고치지 않음).

---

## File Structure

```
src/sb/messenger/slack.py   # 새: SlackApi(urllib), Keychain 토큰, SlackMessenger, Block Kit 질문
src/sb/exclude.py           # 새: 제외 해석(LLM)·반영·되돌리기, state/excluded.jsonl
src/sb/prompts/exclude.md   # 새: 제외 답장 해석 프롬프트
src/sb/bot.py               # stub 채움: process_reply, catch_up, 버튼 답, main(Socket Mode), doctor
docs/notes/slack-setup.md   # 새: 사용자 준비(앱 manifest, Keychain 명령, config, 확인)
tests/fake_slack.py         # 새: 가짜 Slack Web API (메시지·반응·스레드를 메모리에 둠)
tests/test_slack.py, tests/test_exclude.py, tests/test_bot.py
```

### brain 저장소 안 새 경로

| 경로 | 형식 | 쓰는 것 |
| --- | --- | --- |
| `state/slack/applied.jsonl` | 줄마다 `{"v":1,"reply_ts","thread_ts","channel","date","holder":"bot"\|"routine","device","at","excluded":[n…],"undone":[n…],"errors":[str…],"summary":str}` | 답장 하나를 반영한 뒤 (lock 안) |
| `state/excluded.jsonl` | 줄마다 `{"v":1,"op":"exclude"\|"undo","date","n","stage","action","note_id","title","type","reason","undo_version","reply_ts","device","at"}` | 항목 하나를 제외하거나 되돌린 뒤 (lock 안). 2a·2c는 읽기만 한다. 지금 제외 중인지는 `(date, n)`별 마지막 줄의 `op`로 본다 |

### 기기 로컬 새 경로

| 경로 | 담는 것 |
| --- | --- |
| `~/.second-brain/state/<purpose>/bot-access-ok` | 봇이 마지막으로 접근 `ok`를 받은 probe의 ts (ACCESS_WINDOW 계산) |
| `~/.second-brain/logs/bot-<date>.log` | 봇 로그 |

### Keychain (D31, D86)

| 서비스 | 계정 | 값 |
| --- | --- | --- |
| `dev.second-brain.<purpose>.slack-bot` | `second-brain` | bot 토큰 `xoxb-…` |
| `dev.second-brain.<purpose>.slack-app` | `second-brain` | app-level 토큰 `xapp-…` (봇만 씀) |

사용자 안내 명령(값은 프롬프트로 받아 셸 기록에 남기지 않는다):

```bash
security add-generic-password -U -a second-brain -s dev.second-brain.personal.slack-bot -w
security add-generic-password -U -a second-brain -s dev.second-brain.personal.slack-app -w
```

읽기는 `/usr/bin/security find-generic-password -a second-brain -s <서비스> -w`. `security`로 만든 항목은 `security` 자신이 접근 목록에 들어 있어 launchd 아래에서도 확인 창 없이 읽힌다(Task 8에서 실제 확인).

### config.json의 messenger

```json
{"type": "slack", "user": "U0123ABCD", "channel": null}
```

- `user`(필수): 답장·버튼을 받아들일 Slack 사용자 ID. 보고를 받는 사람이다.
- `channel`(선택): `null`이면 봇과 `user`의 DM을 `conversations.open`으로 열어 쓴다(결정 Q1). 채널 ID(`C…`/`G…`)를 주면 그 채널에 보낸다.

---

### Task 1: Slack Web API, 토큰, SlackMessenger

**Files:**
- Create: `src/sb/messenger/slack.py`, `tests/fake_slack.py`
- Test: `tests/test_slack.py`

**Interfaces:**
- Consumes: `sb.messenger.MessengerError`, `Question`, `question_to_dict`. `Config`
- Produces:
  - `class SlackError(MessengerError)`: `method`, `error`(Slack의 `error` 코드 또는 `"http-<code>"`, `"network"`). 문구에 토큰이 없다.
  - `KEYCHAIN_ACCOUNT = "second-brain"`, `bot_service(purpose)`, `app_service(purpose)`
  - `read_token(service: str, run=subprocess.run) -> str`: 없거나 실패면 `SlackError(error="no-token")`. 값의 앞뒤 공백을 지운다.
  - `class SlackApi`:
    - `__init__(self, token: str, opener=urllib.request.urlopen, sleep=time.sleep, timeout=30.0)`
    - `call(self, method: str, **params) -> dict`: `https://slack.com/api/<method>`에 POST. `Authorization: Bearer`. 늘 `application/x-www-form-urlencoded`(리뷰 1-1·2: 모든 메서드가 form을 받는다. 목록·객체 값은 JSON 글). `ok`가 false면 `SlackError(method, error)`. HTTP 429는 `Retry-After`≤30초면 한 번 기다려 다시, 아니면 `SlackError(error="ratelimited")`. `URLError`·시간 초과는 `SlackError(error="network")`.
    - `upload(self, url: str, data: bytes) -> None`: `files.getUploadURLExternal`이 준 주소에 바이트를 POST(토큰 헤더 없음).
  - `class SlackMessenger`:
    - `__init__(self, cfg: Config, api: Optional[SlackApi] = None, token_reader=read_token)`: `cfg.messenger`의 `user`가 없으면 `MessengerError`. api가 없으면 bot 토큰으로 만든다.
    - `channel(self) -> str`: 설정 `channel`, 없으면 `conversations.open(users=user)`의 채널 ID를 한 번 구해 둔다.
    - `send_text(text, thread=None) -> str`: `chat.postMessage(channel, text, thread_ts?, unfurl_links=False)` → 메시지 `ts`가 ref다. 채널은 설정으로 하나뿐이라 ref에 넣지 않는다.
    - `send_file(path, comment="", thread=None) -> str`: `files.getUploadURLExternal(filename, length)`(form) → `upload(upload_url, bytes)` → `files.completeUploadExternal(files=[{"id","title"}], channel_id, thread_ts?, initial_comment?)`(form, `files`는 JSON 문자열). ref는 `"file:<file_id>"`. 파일을 읽지 못하면 `MessengerError`.
    - `ask(q, thread=None) -> str`: `chat.postMessage`에 `text`(알림용 대체 글)와 `blocks`: `section`(q.text) + `actions`(`block_id = "sbq:<qid>"`, 버튼마다 `action_id = "sbq-<i>"`, `value = <option value>`, `text = <label>`) → `ts`.
  - `question_blocks(q) -> list`, `parse_action(payload: dict) -> Optional[tuple[str, str]]`: `block_actions` payload에서 `(qid, value)`. 우리 버튼(`sbq:`)이 아니면 None.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_call_json_and_auth_header()          # 가짜 opener: URL·Bearer·JSON 본문, 응답 {"ok":true,"ts":"1.2"}
def test_call_form_encoding()                 # form=True → x-www-form-urlencoded, files는 JSON 문자열
def test_call_slack_error_has_no_token()      # {"ok":false,"error":"channel_not_found"} → SlackError.error, str(e)에 토큰 없음
def test_ratelimit_retry_once()               # 429 Retry-After 2 → sleep(2) 뒤 성공; 두 번째도 429면 SlackError("ratelimited")
def test_ratelimit_too_long()                 # Retry-After 120 → 기다리지 않고 SlackError
def test_network_error()                      # URLError → SlackError("network"), MessengerError의 하위 클래스
def test_read_token_keychain()                # run 대역: argv에 -a second-brain -s dev.second-brain.personal.slack-bot -w; 반환값 strip
def test_read_token_missing()                 # 종료 코드 44 → SlackError("no-token")
def test_messenger_requires_user()            # messenger {"type":"slack"} → MessengerError
def test_send_text_dm_opens_once(fake)        # channel 없음 → conversations.open 1번, postMessage 2번 모두 같은 D 채널; ref == ts
def test_send_text_thread(fake)               # thread="1.2" → thread_ts
def test_send_file_three_steps(fake, tmp_path) # getUploadURLExternal(length=바이트 수) → upload → completeUploadExternal(thread_ts); ref "file:F1"
def test_ask_blocks(fake)                     # actions block_id "sbq:<qid>", 버튼 value·label, 대체 text
def test_parse_action()                       # block_actions payload → (qid, value); 다른 block_id → None
def test_get_messenger_slack(tmp_path)        # get_messenger({"type":"slack","user":"U1"}) + token_reader 대역 → SlackMessenger
def test_module_has_no_slack_sdk()            # sb.messenger.slack을 import해도 sys.modules에 slack_sdk 없음 (D89)
```

`tests/fake_slack.py`의 `FakeSlack`은 `SlackApi.call`과 같은 꼴(`call(method, form=False, **params)`)이다. 채널별 메시지(ts 자동 증가), 스레드 답장, 반응(`reactions.add`의 `already_reacted`, `reactions.remove`의 `no_reaction`), `conversations.replies`, `chat.update`, `auth.test`(`user_id = "UBOT"`)를 메모리에서 흉내 내고, 부른 순서를 `calls`에 남긴다. 특정 메서드를 한 번 실패시키는 `fail_next(method, error)`를 둔다.

- [ ] **Step 2: 실패 확인** — Run: `.venv/bin/python -m pytest -W error::ResourceWarning tests/test_slack.py -q` / Expected: import 실패
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 같은 명령 / Expected: all passed
- [ ] **Step 5: Commit** — `git commit -m "feat: Slack Web API(urllib)와 SlackMessenger"`

---

### Task 2: 제외 반영과 되돌리기 (`sb.exclude`)

제외는 보고 항목 하나를 "그 항목이 하기 전"으로 되돌리는 것이다(D76, D80). 항목마다 **이미 된 상태인지 먼저 보고** 된 것은 건너뛴다. 이것이 끊긴 뒤 다시 처리해도 같은 결과가 되는 바탕이다(아래 "끊겨도 같은 결과").

**제외 처리 표** (`ReportItem.action` 기준):

| 항목 action | 제외 처리 | 이미 된 상태 (건너뜀) |
| --- | --- | --- |
| `create` | `store.archive(note_id, "제외")` | 노트가 `archive/` 안 |
| `move_tier` (승급 base→important, 강등 important→base) | `store.move_tier(note_id, <prev_path의 계층>)` | 노트가 이미 그 계층 |
| `update`, `archive`, `restore` (추출 고침, lint 합침·고침, 미사용 보관) | `store.restore(item.version)` | 노트의 지금 내용이 보관본 내용과 같음 |
| 그 밖, 또는 `version`이 없는데 restore가 필요 | 거부: `"되돌릴 보관본 없음"` | — |

- `move_tier`를 `restore`로 하지 않는 것은 승급 뒤에 고친 내용을 잃지 않으려는 것이다(설계 "단기 → 장기: 단기기억으로 되돌린다").
- `restore`는 그 항목 뒤에 같은 노트가 또 바뀌었어도 보관본으로 되돌린다. 지금 내용은 `restore`가 `archive/versions/`에 먼저 남기므로 잃지 않는다(설계대로 감수, 되짚는 답에 "이후 바뀐 내용은 archive/versions에 있음"을 붙이지 않음 — YAGNI).

**되돌리기(undo)**: 사용자가 "되돌려"라고 하면, 제외 때 남긴 `undo_version`(제외 op가 돌려준 `Applied.version`)으로 `store.restore`하고 보고 항목의 제외 표시를 지운다. 이미 된 상태: 노트 내용이 `undo_version` 보관본과 같음.

**Files:**
- Create: `src/sb/exclude.py`
- Test: `tests/test_exclude.py`

**Interfaces:**
- Consumes: `NoteStore`(`archive`, `move_tier`, `restore`, `get`), `report.Report`·`load_items`, `fsio.append_jsonl`, `state_dir`
- Produces:
  - `EXCLUDED = "excluded.jsonl"`, `excluded_path(cfg) -> Path`
  - `@dataclass class ItemResult: n: int; ok: bool; text: str` (`text`는 되짚는 답의 한 줄)
  - `exclude_item(cfg, store, report: Report, n: int, reason: str, *, reply_ts: str, device: str, now) -> ItemResult`
    1. 항목이 없으면 `ok=False, "<n>번은 이 보고에 없음"`. 이미 `excluded`면 `ok=True, "<n>번은 이미 제외됨"`(아무것도 바꾸지 않음).
    2. 위 표대로 노트를 되돌린다(이미 된 상태면 건너뜀). `OpError`면 `ok=False`, 그 문구.
    3. `report`의 그 항목 `excluded = reason or "이유 없음"` → `report.write()`.
    4. `excluded.jsonl`에 `op:"exclude"` 한 줄.
  - `undo_item(cfg, store, report, n, *, reply_ts, device, now) -> ItemResult`: 제외되지 않았으면 `ok=False`. `excluded.jsonl`의 그 `(date, n)` 마지막 `exclude` 줄의 `undo_version`으로 되돌리고, `excluded = None` → `write()`, `op:"undo"` 한 줄.
  - `active_exclusions(cfg) -> list[dict]`: `(date, n)`별 마지막 줄이 `exclude`인 것. 2a·2c가 "사용자가 뺀 것" 예시로 읽는다.
  - **report 객체 규칙:** 부르는 쪽이 넘긴 `Report`를 고친다. 루틴 `catch_up`이 오늘 보고를 제외할 때는 `ctx.report`를 넘긴다. 따로 읽은 객체로 고치면 루틴 끝의 `ctx.report.write()`가 표시를 덮어쓰기 때문이다.

- [ ] **Step 1: 실패하는 테스트 작성** (tmp brain, `NoteStore`로 항목을 실제로 만든 뒤 `Report`에 `add`)

```python
@pytest.mark.parametrize("kind", ["create", "update", "promote", "demote", "lint_update", "archive"])
def test_exclude_table(kind, brain)             # 표의 행마다: 제외 뒤 노트 상태(경로·계층·내용)가 항목 전과 같음,
                                                # 보고 md에 "(제외됨: 틀림)", excluded.jsonl 1줄(op exclude, undo_version 있음)
@pytest.mark.parametrize("kind", [...같은 6개])
def test_exclude_twice_is_noop(kind, brain)     # 두 번째 → "이미 제외됨", 노트·versions 파일 수·jsonl 줄 수 그대로
@pytest.mark.parametrize("kind", [...같은 6개])
def test_exclude_resume_after_note_op(kind, brain)  # 노트만 되돌린 상태(보고 표시·jsonl 없음)에서 다시 → 노트 그대로, 표시·jsonl 1줄
def test_exclude_missing_number(brain)          # 99번 → ok False, 아무것도 안 바뀜
def test_exclude_no_version(brain)              # update 항목인데 version None → ok False "되돌릴 보관본 없음"
def test_undo_restores(kind, brain)             # 제외 → 되돌리기 → 노트가 제외 전과 같음, 보고 표시 없음, jsonl 2줄(exclude, undo)
def test_undo_not_excluded(brain)               # 제외 안 한 번호 → ok False
def test_active_exclusions(brain)               # exclude 2개, 그중 1개 undo → 1개
def test_today_report_object_kept(brain)        # 넘긴 Report 객체의 항목에 표시가 들어가고, 그 객체로 다시 write해도 표시가 남음
```

- [ ] **Step 2: 실패 확인** — Run: `.venv/bin/python -m pytest -W error::ResourceWarning tests/test_exclude.py -q` / Expected: import 실패
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 같은 명령 / Expected: all passed
- [ ] **Step 5: Commit** — `git commit -m "feat: 보고 항목 제외와 되돌리기"`

---

### Task 3: 제외 답장 해석 (LLM)

**Files:**
- Create: `src/sb/prompts/exclude.md`
- Modify: `src/sb/exclude.py`
- Test: `tests/test_exclude.py`

**Interfaces:**
- Consumes: `ctx.llm`과 같은 꼴의 `llm(prompt, schema, *, model, max_turns, timeout) -> LlmResult`
- Produces:
  - `INTERPRET_SCHEMA`: `{"exclude":[{"n":int,"reason":str}], "undo":[int], "unclear":str}` (모두 필수, `unclear`는 이해하지 못한 부분 한 줄 또는 `""`)
  - `@dataclass class Plan: exclude: list[tuple[int, str]]; undo: list[int]; rejected: list[str]; unclear: str`
  - `build_prompt(report: Report, reply_text: str, history: list[dict]) -> str`: `prompts/exclude.md`에 다음을 넣는다.
    - 보고 항목 목록: `n. [stage/action] title — reason (제외됨: …)` 
    - 이 스레드에서 앞서 반영한 것(`applied.jsonl`의 같은 `thread_ts` 줄의 `excluded`·`undone`). "되돌려"처럼 번호 없는 답을 풀기 위해서다.
    - 사용자 답장 글
  - `interpret(llm, report, reply_text, history) -> Plan`: 검사한다.
    - 알아볼 수 없는 요청, 없는 번호, 같은 번호가 exclude와 undo에 둘 다 → 그 번호만 `rejected`에 문구로 넣는다.
    - 같은 번호 중복은 하나로 합친다.
    - **구현 중 바뀜:** "이미 제외됨"·"제외되지 않음"처럼 지금 상태에 달린 검사는 `interpret`가 아니라 lock 안의 `exclude_item`·`undo_item`이 한다. 끊긴 답장을 다시 해석하면 그 답장이 이미 반영한 번호가 "이미 제외됨"으로 거부돼, 한 번에 돈 것과 결과(`applied.jsonl`·되짚는 답)가 달라지기 때문이다. 같은 답장(`reply_ts`)이 한 제외·되돌리기는 다시 처리할 때 "한 것"으로 돌려준다.
  - 프롬프트는 "판단만, 파일을 읽을 필요 없음, 번호는 보고 목록에 있는 것만"을 적는다. 도구 호출이 필요 없으므로 `max_turns=3`.

- [ ] **Step 1: 실패하는 테스트 작성** (가짜 llm: 정해진 `data`를 돌려주고 받은 prompt를 남김)

```python
def test_prompt_has_items_history_reply()     # 항목 줄, 앞서 제외한 번호, 답장 글이 prompt에 있음
def test_interpret_ok()                       # {"exclude":[{"n":3,"reason":"틀림"},{"n":5,"reason":""}],"undo":[],...} → Plan
def test_interpret_rejects_bad_numbers()      # 없는 번호(99, undo 98) → rejected 2줄, 나머지 유지
def test_rerun_of_same_reply_counts_as_done() # 같은 reply_ts의 다시 처리 → excluded/undone, 다른 답장 → skip/error
def test_interpret_dedup_and_conflict()       # exclude [3,3] → 1개; exclude 3 + undo 3 → 둘 다 rejected
def test_interpret_passes_limits()            # llm이 model="sonnet", max_turns=3, timeout=180으로 불림
```

- [ ] **Step 2: 실패 확인** — Run: 위와 같은 파일 / Expected: 새 테스트 실패
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — Expected: all passed
- [ ] **Step 5: Commit** — `git commit -m "feat: 제외 답장 해석"`

---

### Task 4: 답장 처리 공통 함수와 루틴 3단계 `catch_up`

답장 하나를 처리하는 순서는 봇과 루틴이 같다. 차이는 "접근 확인·lock을 누가 하는가"뿐이라, 그 부분을 `Env`로 넘긴다.

**`process_reply(env, reply) -> str`** (결과 한 단어: `applied`, `repaired`, `skipped-busy`, `skipped-access`, `skipped-other`, `llm-failed`)

1. 👀(`eyes`)를 단다. 봇이면 `already_reacted`일 때 손을 뗀다(`skipped-other`, 다른 봇이 처리 중, D86). 루틴이면 `already_reacted`를 무시하고 계속한다(남은 👀는 죽은 봇의 흔적일 수 있고, 루틴은 lock을 쥐고 있어 겹치지 않는다).
2. 보고 날짜: `report.find_by_message_ref(cfg, thread_ts)`. 없으면 👀를 떼고 `skipped-other`(보고 스레드가 아님).
3. `applied.jsonl`에 `reply_ts`가 있으면 4–8을 건너뛰고 9로 간다(`repaired`: ✅가 빠진 채 끊긴 경우).
4. (봇만) 접근 확인 `env.access_ok()` → 아니면 👀를 떼고 `skipped-access`.
5. (봇만) `lock.acquire(holder="bot", ttl=BOT_TTL)` → `LockBusy`면 👀를 떼고 `skipped-busy`. 루틴은 이미 쥐고 있다.
6. lock 안에서 `applied.jsonl`을 다시 본다(그사이 다른 쪽이 반영했으면 9로).
7. 해석: `exclude.interpret(env.llm, report, text, history)`. `LlmError`면 👀를 떼고 `llm-failed`(✅ 없음 → 다음 `catch_up`이 다시 본다). 리뷰 2-3: 해석(LLM)은 막힐 수 있는 것(4·5)을 다 지난 뒤 lock 안에서 한다. 루틴 `catch_up`과 같다(봇 lock TTL 300초 > LLM 시간 제한 180초, 반영 전에 `refresh`).
8. 반영: `NoteStore`를 scan하고(루틴은 `ctx.store`), 항목마다 `exclude_item`·`undo_item`(항목 사이에 `lock.refresh`). 그 뒤 `applied.jsonl`에 한 줄(되짚는 글 `summary` 포함). lock을 푼다(봇).
9. ✅(`white_check_mark`)를 단다(`already_reacted`는 성공으로 본다). 👀를 뗀다.
10. 스레드에 `summary`를 답한다. 예:
    ```
    제외함: 3번 <title> (틀림) · 5번 <title> (이유 없음)
    되돌림: 2번 <title>
    못 함: 99번은 이 보고에 없음
    ```
    해석할 것이 없었으면 `"제외할 번호를 찾지 못함: <unclear>"`. 이때도 7–9를 해서 ✅를 단다(매일 다시 해석하지 않게).

**끊겨도 같은 결과** (carryover "끊겨도 다시 돌리면 같은 결과"를 2b에 적용). 새 장치를 더하지 않고 이미 있는 것으로 막는다.

| 끊긴 지점 | 남은 상태 | 다시 처리할 때 | 막는 장치 |
| --- | --- | --- | --- |
| 1–7 사이 | 👀만, 저장소 그대로 | 처음부터 | ✅ 없음 → `catch_up`이 고름 |
| 8, 항목 몇 개만 반영 | 일부 노트 되돌림, 일부 표시 | 다 된 항목은 건너뛰고 나머지 | 항목별 "이미 된 상태" 검사(Task 2), `excluded` 표시 |
| 8, 노트는 되돌렸고 표시 전 | 노트만 바뀜 | 노트 op 건너뛰고 표시·jsonl | 항목별 "이미 된 상태" 검사 |
| 8, `applied.jsonl` 뒤, ✅ 전 | 다 반영, ✅ 없음 | ✅ 달고 summary 답 | `applied.jsonl` (3·7) |
| 9 뒤, summary 전 | ✅ 있음, 답 없음 | 다시 처리하지 않음 | ✅ (되짚는 답 하나를 잃는 것은 감수) |
| 봇 lock이 만료된 채 죽음 | 남의 lock | 5분 뒤 넘겨받음 | lock TTL |

두 봇·봇과 루틴의 겹침은 👀(`already_reacted`, Slack 서버가 판정)와 lock, lock 안의 `applied.jsonl` 재확인으로 막는다.

**`catch_up(ctx) -> StepResult`** (루틴 3단계, 루틴 lock 안)
- `ctx.messenger`가 `SlackMessenger`가 아니면 `skipped`("Slack 아님").
- `state/reports/*.json` 중 날짜가 `CATCH_UP_DAYS` 안이고 `message_refs`가 있는 것마다 `conversations.replies(channel, ts)`를 읽는다(cursor 따라감).
- 답장 고르기 `pending_replies(messages, user, bot_user_id)`: 부모가 아니고, `user`가 설정 사용자이고, `bot_id`가 없고 `subtype`은 없거나 `thread_broadcast`이고(리뷰 1-5), 봇 사용자(`auth.test`)의 ✅가 없는 것.
- 하나씩 `process_reply`(루틴 `Env`: `llm = ctx.llm`, `store = ctx.store`, 접근·lock은 이미 됨). 오늘 보고면 `ctx.report`를 넘긴다(Task 2 report 객체 규칙).
- Slack 오류(`SlackError`)는 그 보고만 건너뛰고 로그. 단계는 실패시키지 않는다(보내기 실패와 같은 원칙).
- 결과 `StepResult("ok", f"답장 {k}개 반영, {m}개 미룸")`, `counts`.

**Files:**
- Modify: `src/sb/bot.py`
- Test: `tests/test_bot.py`

**Interfaces:**
- Produces:
  - `APPLIED = "slack/applied.jsonl"`, `applied_ts(cfg) -> set[str]`, `thread_history(cfg, thread_ts) -> list[dict]`
  - `@dataclass class Reply: channel: str; thread_ts: str; ts: str; user: str; text: str`
  - `@dataclass class Env: cfg; api: SlackApi; holder: str; llm; now: Callable[[], datetime]; log; store: Optional[NoteStore]; report_for: Callable[[str], Report]; access_ok: Optional[Callable[[], bool]]; lock: Optional[Lock]` (봇은 `lock=None`이고 8에서 잡음)
  - `process_reply(env: Env, reply: Reply) -> str`
  - `pending_replies(messages: list[dict], user: str, bot_user_id: str) -> list[Reply]`
  - `catch_up(ctx) -> StepResult` (진입점 이름 유지)

- [ ] **Step 1: 실패하는 테스트 작성** (tmp brain, `FakeSlack`, 가짜 llm, `Report`에 항목을 만든 뒤 `message_refs`에 보고 ts)

```python
def test_reply_applied(env)                    # "3번 제외" → 노트 archive, 보고 표시, applied 1줄, 반응 ✅만(👀 뗌), 스레드 답 1개
def test_reply_already_reacted_bot(env)        # 👀를 다른 봇이 먼저 → skipped-other, 저장소 그대로
def test_reply_busy(env)                       # 남의 유효한 lock → skipped-busy, 👀 없음, ✅ 없음, 저장소 그대로
def test_reply_no_access(env)                  # access_ok False → skipped-access, 👀 없음
def test_reply_llm_error(env)                  # LlmError → llm-failed, 👀 없음, 다시 처리하면 applied
def test_reply_not_report_thread(env)          # 모르는 thread_ts → skipped-other
def test_reply_nothing_to_do(env)              # exclude·undo 빈 배열 → "제외할 번호를 찾지 못함", ✅, applied 1줄
@pytest.mark.parametrize("point", ["after_eyes", "after_note_op", "after_mark", "after_excluded_jsonl",
                                   "after_item_1_of_2", "after_applied", "after_check"])
def test_interrupted_then_rerun_same_result(point, env)
    # 그 지점에서 Crash를 내고 끊은 뒤 catch_up으로 다시 → 노트 파일·보고 JSON·excluded.jsonl·applied.jsonl·✅가
    # 끊기지 않고 한 번 돈 것과 같다 (archive/versions 파일 수는 같거나 restore 사본만큼 많을 수 있음 — 내용 비교에서 뺌)
def test_two_bots_one_applies(env)             # 같은 답장으로 process_reply 두 번(두 번째는 👀 already_reacted) → 반영 1번
def test_bot_and_routine_overlap(env)          # 봇이 👀만 단 채 남음 → catch_up이 처리, 반영 1번
def test_catch_up_skips_checked(env)           # ✅ 있는 답장·다른 사용자·봇 글·subtype 있는 글·부모 → 처리 안 함
def test_catch_up_days_window(env)             # 15일 전 보고 스레드는 읽지 않음
def test_catch_up_today_uses_ctx_report(env)   # 오늘 보고 항목 제외 → ctx.report 항목에 표시, 루틴 끝 write 뒤에도 남음
def test_catch_up_not_slack(ctx_file)          # FileMessenger → skipped
def test_catch_up_slack_error_continues(env)   # 한 보고의 replies가 SlackError → 다른 보고는 처리, StepResult ok
```

- [ ] **Step 2: 실패 확인** — Run: `.venv/bin/python -m pytest -W error::ResourceWarning tests/test_bot.py -q` / Expected: 실패
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — Expected: all passed
- [ ] **Step 5: Commit** — `git commit -m "feat: 보고 스레드 답장 반영과 루틴 Slack 응답 점검"`

---

### Task 5: 버튼 답

**`handle_action(env, payload) -> str`**
1. `parse_action`이 None이면 무시. 누른 사람이 설정 사용자가 아니면 무시.
2. 접근 확인 → 아니면 그 메시지 스레드에 `"지금은 반영할 수 없음(드라이브 접근 확인 전). 잠시 뒤 다시 눌러 주세요"`. 버튼은 남긴다.
3. `lock.acquire(holder="bot")` → 바쁘면 같은 꼴로 "다른 기기가 정리 중" 안내.
4. lock 안에서 `messenger.dispatch_answer(cfg, qid, value, by=user, now)` → 되짚는 한 줄.
5. `chat.update`로 질문 메시지를 바꾼다: 원래 질문 글 + `"→ <label> (<되짚는 한 줄>)"`, 버튼 없음. 다시 누를 수 없게 하려는 것이다.

- 겹침은 `mark_answered`(2-0, 질문 파일의 status)가 막는다. 두 번째는 `"이미 처리됨"`으로 `chat.update`만 한다.
- 처리기 안에서 끊기면 질문은 `answered`로 남는다(2-0 `dispatch_answer`는 예외 때만 `reopen_question`). **2c 계약:** `on_*_answer` 처리기는 다시 불려도 같은 결과여야 하고, 끊긴 경우를 위해 2c가 자기 상태로 확인한다. 2b는 이 계약을 계획서에 적어 2c로 넘긴다.
- 연결된 봇이 없을 때 누른 버튼은 Slack이 사용자에게 오류를 보여 준다. 질문은 open으로 남아 다음 루틴이 다시 보낸다(설계 12). 따로 다시 읽지 않는다.

**Files:** Modify `src/sb/bot.py` / Test `tests/test_bot.py`

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_action_dispatches(env, monkeypatch)  # ANSWER_HANDLERS를 테스트 처리기로 → 처리기 1번, chat.update 블록에 actions 없음
def test_action_twice(env)                    # 두 번 → 처리기 1번, 두 번째 update 글에 "이미 처리됨"
def test_action_other_user(env)               # 다른 user → 처리기 안 부름, update 없음
def test_action_no_access_keeps_buttons(env)  # access False → 처리기 안 부름, 안내 글 1개, update 없음
def test_action_busy(env)                     # 남의 lock → 안내 글, 질문 open 그대로
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `git commit -m "feat: 버튼 답을 봇에서 반영"`

---

### Task 6: 상주 봇 `bot.main`

**점검 주기와 접근 창 (D86, D87).** 2-0의 `check_access`는 판정할 probe가 올라갔을 때만 `ok`이고, 새 probe를 쓴 뒤 그것이 올라가기까지(15분–1시간)는 `pending`이다. 그래서 `check_access`가 `ok`일 때만 연결하면 봇은 대부분 끊겨 있다. 봇은 이렇게 본다.
- `CHECK_INTERVAL`(300초)마다:
  1. `call_within(write_probe, PROBE_BUDGET)`(Stop hook 깨우기와 같은 방법, 같은 probe 칸을 같이 쓴다).
  2. `check_access` → `ok`면 로컬 `bot-access-ok`에 그 probe의 ts를 적는다.
  3. **접근됨** = `now - bot-access-ok ≤ ACCESS_WINDOW`(2시간). 접근됨이고 연결 안 됨 → 연결, 그리고 한 번 훑기(아래). 접근 안 됨이고 연결됨 → 끊기.
- 반영 직전의 "업로드 다시 확인"(D86)도 같은 "접근됨"을 쓴다. 반영 직전에 `check_access`를 한 번 더 불러 결과를 반영한 뒤 창을 본다.
- WORKS가 로그아웃되면 probe가 올라가지 않아 길어야 `ACCESS_WINDOW` 뒤에 끊긴다. 그 사이 이 기기가 받은 답장은 반영되고, 쓴 파일은 다시 로그인한 뒤 올라간다(D86에서 확인한 동작). 충돌은 충돌 사본 점검이 잡는다.

**연결했을 때 한 번 훑기.** 연결할 때마다 `catch_up`과 같은 훑기(`CATCH_UP_DAYS` 안 보고 스레드의 ✅ 없는 답장)를 봇 `Env`로 한다. 기기가 모두 잠든 사이 온 답장을 다음 날 루틴까지 미루지 않으려는 것이다(결정 Q3).

**Socket Mode.**
- `connect_socket(app_token, on_request)` 안에서만 `from slack_sdk.socket_mode import SocketModeClient`를 import한다. pydeps에 없으면 로그 한 줄 + 종료 코드 1(launchd가 30초 뒤 다시 띄움. 설치기를 다시 돌리면 고쳐짐).
- 요청마다 바로 ack(`SocketModeResponse(envelope_id)`)하고, 처리는 큐 하나와 작업 스레드 하나로 차례로 한다(LLM이 길어도 ack가 늦지 않게, 저장소 쓰기는 한 번에 하나).
- 거르기 `reply_from_event(event, channel, user) -> Optional[Reply]`: `events_api`의 `message`이고, 채널이 설정 채널이고, `user`가 설정 사용자이고, `bot_id`가 없고 `subtype`은 없거나 `thread_broadcast`이고, `thread_ts`가 있고 `ts`와 다른 것만. `interactive`의 `block_actions`는 Task 5로.
- 재연결은 `slack_sdk`의 `auto_reconnect_enabled`에 맡긴다. 접근이 안 될 때만 우리가 끊는다.

**종료 코드** (`KeepAlive: {"SuccessfulExit": false}`, 리뷰 1-6):
- 설정의 messenger가 slack이 아님, 토큰이 Keychain에 없음, `user` 없음 → 로그 한 줄 + 0 (사용자가 고친 뒤 `sb install`을 다시 돌리면 다시 뜬다. 30초마다 같은 오류로 다시 뜨지 않게).
- 그 밖의 예외(pydeps 없음 포함) → 1 (launchd가 다시 띄움).

**Files:** Modify `src/sb/bot.py` / Test `tests/test_bot.py`

**Interfaces:**
- Produces:
  - `CHECK_INTERVAL = 300`, `ACCESS_WINDOW = 7200`, `CATCH_UP_DAYS = 14`
  - `reply_from_event(event: dict, channel: str, user: str) -> Optional[Reply]`
  - `class Bot`: `__init__(cfg, api, app_token, *, connect=connect_socket, access=drive.check_access, write_probe=drive.write_probe, llm=…, clock, sleep, sb_home)`, `tick() -> None`(점검 한 번), `accessible() -> bool`, `on_request(client, req)`, `sweep() -> int`, `run_forever()`
  - `main(args: list[str]) -> int`: `args[0]`이 `run`이면 상주, `doctor`면 Task 7.

- [ ] **Step 1: 실패하는 테스트 작성** (가짜 소켓: `connect`/`disconnect`/`is_connected` 기록, 요청을 손으로 넣음)

```python
def test_tick_connects_when_ok(bot)            # access ok → bot-access-ok 기록, connect 1번, 훑기 1번
def test_tick_keeps_within_window(bot)         # ok 뒤 pending 3번(15분) → 그대로 연결
def test_tick_disconnects_after_window(bot)    # ok 뒤 2시간 넘게 pending → disconnect 1번
def test_tick_writes_probe_even_if_stuck(bot)  # write_probe가 막힘 → PROBE_BUDGET 남짓에 tick 끝남
@pytest.mark.parametrize("event,expected", [   # 거르기 표
    (설정 사용자 스레드 답장, Reply), (다른 사용자, None), (봇 글 bot_id, None), (subtype message_changed, None),
    (thread_ts 없음, None), (부모 ts == thread_ts, None), (다른 채널, None)])
def test_reply_from_event(event, expected)
def test_on_request_acks_first(bot)            # 처리 함수가 오래 걸려도 ack가 먼저 나감, 처리는 작업 스레드
def test_main_not_slack_exits_0(tmp_path)      # messenger null → 0, 로그 한 줄
def test_main_no_token_exits_0(tmp_path)       # token_reader가 no-token → 0, 문구에 서비스 이름
def test_main_no_slack_sdk_exits_1(tmp_path, monkeypatch)  # import 실패 → 1
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: Commit** — `git commit -m "feat: Slack 봇 상주(Socket Mode, 접근 창)"`

---

### Task 7: `sb bot doctor`와 사용자 준비 문서

**`doctor(cfg) -> list[str]`** (한 줄씩 `OK …`/`FAIL …`, 토큰 값은 찍지 않음):
- 설정: messenger type `slack`, `user` 있음
- 토큰: 두 Keychain 항목이 있음(값 없이 서비스 이름만)
- `auth.test`(bot 토큰): 팀·봇 사용자 ID. 응답 헤더 `x-oauth-scopes`에 필요한 scope가 다 있음(빠진 것 이름)
- 채널: 설정 채널, 또는 `conversations.open`으로 연 DM ID
- app 토큰: `apps.connections.open`이 `ok`(연결 주소만 받고 열지 않음)
- pydeps: `slack_sdk` 버전 3.48.0
- LaunchAgent: `launchd.is_loaded(bot_label)`
- 접근: 로컬 `bot-access-ok`와 지금 창 안인지

**`docs/notes/slack-setup.md`** (2-0 계획 "2b 시작 전 사용자가 준비할 것"을 대신하는 실행 안내):
1. 워크스페이스·앱 만들기: 앱 manifest(JSON)를 붙여 한 번에 만든다. manifest에는 Socket Mode, Interactivity, App Home의 Messages 탭(DM 답장 허용), bot scope(`chat:write`, `files:write`, `reactions:read`, `reactions:write`, `im:history`, `im:write`), 이벤트 `message.im`이 들어 있다. 채널을 고르면 `channels:history`/`groups:history`, `message.channels`/`message.groups`로 바꾸는 줄을 적는다.
2. app-level 토큰(`connections:write`) 만들기, 앱 설치로 bot 토큰 받기.
3. Keychain 명령(위 표), 기기마다.
4. `config.json`의 `messenger`를 `{"type":"slack","user":"U…","channel":null}`로 고치고 `sb install`을 다시 실행(봇 LaunchAgent가 올라감).
5. `sb bot doctor`가 모두 `OK`인지 본다.
6. 회사 워크스페이스는 관리자 승인이 필요할 수 있다.

**Files:** Modify `src/sb/bot.py`, `src/sb/cli.py` / Create `docs/notes/slack-setup.md` / Test `tests/test_bot.py`

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_doctor_all_ok(fake)                  # 모든 줄 OK, 토큰 값이 어떤 줄에도 없음
def test_doctor_missing_scope(fake)           # x-oauth-scopes에 reactions:write 없음 → FAIL 줄에 이름
def test_doctor_no_token(tmp_path)            # app 토큰 없음 → FAIL, 서비스 이름
def test_cli_bot_doctor(monkeypatch)          # sb bot doctor → bot.main(["doctor"])
def test_manifest_matches_scopes()            # slack-setup.md의 manifest JSON을 읽어 REQUIRED_SCOPES와 같음
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과
- [ ] **Step 5: 전체 테스트와 3.9 확인** — Run: `.venv/bin/python -m pytest -W error::ResourceWarning -q` 와 `/usr/bin/python3 -c 'import sys; sys.path.insert(0, "src"); import sb.bot, sb.exclude, sb.messenger.slack'` / Expected: all passed, 오류 없음(slack_sdk 없이 import됨)
- [ ] **Step 6: Commit** — `git commit -m "feat: sb bot doctor와 Slack 준비 안내"`

여기까지가 이 브랜치의 구현이다. DONE을 보낸다.

---

### Task 8: 실제 Slack 확인 (사용자 준비 뒤, 따로 승인 — 이 브랜치에서 하지 않음)

코드 변경은 없다(고칠 것이 나오면 따로 커밋). 사용자의 Keychain·`config.json`·LaunchAgent·brain에 쓰는 단계라 **시작 전에 무엇을 어디에 쓰는지 보여 주고 승인을 받는다.** 사용자가 `docs/notes/slack-setup.md` 1–4를 끝낸 뒤 한다.

- [ ] **Step 1:** `sb bot doctor` 모두 OK. launchd 아래에서 Keychain을 확인 창 없이 읽는지 `bot-launchd.log`로 본다.
- [ ] **Step 1b: 보내는 형식(리뷰 1-1·2).** 쓰는 모든 메서드(`auth.test`, `apps.connections.open`, `conversations.open`, `chat.postMessage`(blocks 포함), `chat.update`, `reactions.add`/`remove`, `conversations.replies`, `files.getUploadURLExternal`, 업로드 주소, `files.completeUploadExternal`)가 form으로 성공하는지 `bot-<날짜>.log`와 Slack 화면으로 본다. 특히 파일 업로드(업로드 주소가 `OK - <바이트>` 글로 답함)와 `conversations.replies`(훑기가 답장을 찾음). 가짜 Slack(`tests/fake_slack.py`)의 규칙과 다르면 가짜를 먼저 고치고 코드를 고친다.
- [ ] **Step 2:** 테스트용 보고 하나를 `state/reports/<date>.json`과 노트로 만들고(`NoteStore`), `SlackMessenger`로 요약·파일·버튼 질문을 보낸다. Slack에서 스레드에 파일과 버튼이 보이는지 본다.
- [ ] **Step 3:** 그 스레드에 "1번 제외. 테스트" 답장 → 👀 → ✅ → 되짚는 답, 노트가 archive로 감. "되돌려" → 노트가 돌아옴. "DM에도 보내기"를 켠 답장(`thread_broadcast`)도 같게 처리됨(리뷰 1-5).
- [ ] **Step 4:** 봇을 내린 채(`launchctl bootout`) 답장 → `sb routine run --force`의 `catch_up`이 반영.
- [ ] **Step 5:** 버튼 누름 → 메시지가 답으로 바뀜(2c 전이면 처리기 stub의 "아직 없음").
- [ ] **Step 6: 정리.** 테스트 노트·보고·`state/slack`·`excluded.jsonl` 줄을 사용자에게 보여 주고 승인 뒤 지운다.

---

## 결정 (매니저 경유 사용자 결정, 2026-12-09)

계획 승인 때 열린 질문을 아래로 정했다.

- **공통 파일 A (승인):** `cli.py` `_bot`이 `run`·`doctor`를 받아 `bot.main(args)`에 하위 명령째 넘긴다. Task 7에서 고친다.
- **Q1 보고 받을 곳 → A 봇 DM이 기본.** `channel`이 `null`이면 `conversations.open`으로 DM을 연다. manifest·안내 문서의 기본값은 DM이고, 채널로 바꾸는 줄을 함께 적는다.
- **Q2 봇 접근 창 → A.** `ACCESS_WINDOW = 2시간`, `CHECK_INTERVAL = 5분`.
- **Q3 → A.** 봇이 연결할 때마다 `CATCH_UP_DAYS` 안 보고 스레드의 ✅ 없는 답장을 한 번 훑는다(Task 6).
- **Q4 "되돌려" → A.** 번호가 있으면 그 번호를 되돌린다. 번호가 없으면 같은 스레드에서 바로 앞에 반영한 답장의 제외를 되돌린다(LLM에 스레드 기록을 줌, Task 3).
- **Q5 → 추천대로.**
  - 제외 기록을 관찰 노트로 쌓는 일은 2a Task 10이 맡는다. 2b는 노트를 만들지 않는다.
  - `sb.__version__`은 트랙을 병합할 때마다 매니저가 main에서 올린다. 2b 브랜치에서는 올리지 않는다.
- **범위:** 이 브랜치는 Task 1–7까지다. Task 8(실제 Slack 확인)은 하지 않는다.

## 2a·2c로 넘기는 계약

- **2a:** "사용자가 뺀 것" 예시는 `sb.exclude.active_exclusions(cfg)`로 읽는다(`excluded.jsonl`을 직접 해석하지 않음). 줄 형식은 위 표.
- **2c:**
  - 버튼 답 처리기(`on_*_answer`)는 다시 불려도 같은 결과여야 한다. 처리기 안에서 끊기면 질문은 `answered`로 남는다(Task 5).
  - `Report.add`로 올리는 항목은 Task 2의 "제외 처리 표"로 되돌릴 수 있어야 한다. 특히 `update`·`archive`·`restore` 항목은 `version`이 있어야 한다. 합치기처럼 노트 둘을 바꾸는 것은 항목 둘로 올린다(각각 제외할 수 있음).
  - 처리기는 봇의 lock 안에서 불린다. 오래 걸리는 일(LLM)은 하지 않는다(봇 lock TTL 5분).

## 이 계획이 정한 것 (설계 "구현 때 정할 것" 중 2b 몫)

| 항목 | 정한 것 |
| --- | --- |
| 설정 | `messenger = {"type":"slack","user","channel"}`, `channel` 없으면 DM |
| 토큰 | Keychain `dev.second-brain.<purpose>.slack-bot`·`slack-app`, 계정 `second-brain`, `security`로 읽음 |
| 보내기 | `urllib` Web API. ref는 메시지 ts(파일은 `file:<id>`). 파일은 `getUploadURLExternal` → 올리기 → `completeUploadExternal` |
| 버튼 | `block_id = sbq:<qid>`, 버튼 value = 답. 답하면 `chat.update`로 버튼을 없앰 |
| 답장 처리 | 👀 → 해석 → 접근 → lock → 반영 → `applied.jsonl` → ✅ → 되짚는 답. 봇과 `catch_up`이 같은 함수 |
| 제외 | create → 보관(제외), 계층 이동 → 원래 계층, 나머지 → 보관본으로 되돌림. 항목마다 이미 된 상태면 건너뜀 |
| state 형식 | `state/slack/applied.jsonl`, `state/excluded.jsonl`(exclude·undo 줄) |
| 봇 연결 | 5분마다 probe 쓰기·판정, 마지막 `ok` 뒤 2시간 안이면 연결 |
| 제외 해석 LLM | sonnet, `max_turns 3`, 180초, 도구 없이 보고 목록·스레드 기록·답장만 |

## 구현 중 바뀐 것 (2026-12-09)

- **Task 3:** "이미 제외됨"·"제외되지 않음" 검사를 `interpret`에서 lock 안의 `exclude_item`·`undo_item`으로 옮겼다. 끊긴 답장을 다시 해석할 때 그 답장이 이미 반영한 번호를 거부하지 않게 하려는 것이다(Task 3 절에 적음).
- **Task 4:** ✅를 새로 달았을 때만 되짚는 답을 보낸다. ✅가 이미 있으면(앞에서 끝까지 함) 답을 다시 하지 않는다.
- **Task 5:** 이미 답한 질문의 버튼을 또 누르면 메시지를 `→ 이미 처리됨`으로 바꾼다(지금 누른 답을 적지 않음).
- **Task 6·7 (승인된 `cli.py` 변경):** `cli._bot`이 하위 명령째(`["run"]`, `["doctor"]`) `bot.main`에 넘긴다. 전에는 `args[1:]`(빈 목록)을 넘겨, 새 `main`이 사용법 오류(2)로 끝나 launchd가 30초마다 다시 띄웠을 것이다.
- **`tests/test_launchd.py::test_bot_plist_restarts_only_on_failure`:** stub 시절 단언 `bot.main([]) == 0`을 "Slack 설정이 없는 봇은 `main(["run"])`이 0으로 끝난다"로 바꿨다. 리뷰 1-6의 뜻(설정 없는 봇이 30초마다 다시 뜨지 않음)은 그대로다. 테스트 안에서 실제 `~/.second-brain/config.json`을 읽지 않게 `SB_CONFIG`를 임시 설정으로 둔다.
- **`sb bot doctor`의 scope 검사:** 보낼 곳에 따라 필요한 scope가 다르다(`required_scopes`): DM은 `im:history`·`im:write`, 공개 채널은 `channels:history`, 비공개 채널은 `groups:history`.

## 리뷰 1에서 고친 것 (2026-12-09)

- **보내는 형식(리뷰 1-1·2):** `SlackApi.call`은 메서드와 상관없이 form으로만 보낸다(`form=` 인자 없앰). JSON 본문은 읽기 메서드(`conversations.replies`, `auth.test`)와 파일 업로드 메서드가 받지 않는다. 업로드 주소는 JSON이 아닌 글로 답하므로 `upload`는 HTTP 상태만 본다. `tests/fake_slack.py`는 `urlopen` 대역이 되어 진짜 `SlackApi`를 그 위에서 돌리고, 읽기·파일 메서드에 JSON 본문이 오면 실제처럼 실패하고 업로드 주소는 글로 답한다. 실제 확인은 Task 8 Step 1b.
- **👀(리뷰 1-3):** `process_reply`는 ✅로 끝나지 않은 시도(미룸·예외)에서 한 곳에서 👀를 뗀다. 프로세스가 죽어 남은 👀만 루틴 `catch_up`이 받는다.
- **미룬 답장(리뷰 1-4, 리뷰 2에서 바꿈):** 미룸 = `RETRY_STATES`(skipped-access, skipped-busy, slack-transient)와 일시적 오류로 읽지 못한 스레드. 봇은 미룸이 있으면 연결돼 있는 동안 다음 점검(`CHECK_INTERVAL`) 때 다시 훑는다. skipped-other(다른 봇이 처리 중)는 미룸이 아니다.

## 리뷰 2에서 고친 것 (2026-12-09)

- **규칙 하나:** 5분 재시도는 LLM을 부르기 전에 막힌 것(접근 안 됨, lock 바쁨, 일시적 Slack 오류 `SlackError.transient`)만 한다. 그리고 LLM 전에 막히는지 먼저 본다(위 4–7 순서). LLM 실패·다시 해도 같은 Slack 오류(`thread_not_found`, `missing_scope` 등)·그 밖의 예외는 봇이 접어 두고(`Bot.parked`, 열쇠는 답장 ts와 글) 루틴의 하루 한 번 `catch_up`에 맡긴다. 봇이 연결돼 있는 동안 한 답장의 LLM 호출 수는 5분 재시도로 늘지 않는다.
- **👀 소유(리뷰 2-4):** 실패한 시도는 이 시도가 단 👀만 뗀다. 남(죽은 봇)이 단 👀는 루틴이 반영해 ✅를 달 때만 정리한다.
- **답장 판정(리뷰 1-5):** `user_reply` 하나를 실시간 이벤트(`reply_from_event`)와 훑기(`pending_replies`)가 같이 쓴다. subtype은 `thread_broadcast`만 받는다.

## 리뷰에서 넘긴 것 (사용자 결정, 2026-12-09)

리뷰 1:

- **6. `exclude.find_version`:** 이미 되돌려진 듯 보이는 노트를 제외할 때 관계없는 뒤 op(예: 루틴의 '미사용' 보관)의 버전을 `undo_version`으로 잡을 수 있다. 며칠 지난 항목 제외와 되돌리기가 겹쳐야 생기고 `archive/versions/`로 복구할 수 있다.
- **7. ✅ 뒤 되짚는 답 실패:** ✅ 뒤 `chat.postMessage`가 실패하면 되짚는 답이 다시 오지 않는다. 반영은 됐고 확인 답장 하나만 잃는다(끊김 표의 after_check와 같음).
- **8. `SlackMessenger.channel()`:** `conversations.open`이 ok인데 채널 id가 비어 있으면 빈 값을 기억할 수 있다. 사실상 없는 경우다.

리뷰 2:
- **`sweep` 안의 예외:** `process_reply`가 `SlackError` 밖의 예외(OSError 등)로 끝나면 훑기 전체가 멈춘다. 남은 답장은 다음 훑기·`catch_up`이 본다. 봇에서는 그 답장이 접히지 않아, 다른 미룸 때문에 다시 훑으면 그 답장의 LLM을 다시 부를 수 있다.
- **`http.client.IncompleteRead`:** 응답을 읽다 끊긴 `HTTPException`이 `SlackError`로 바뀌지 않는다.
- **첨부 파일 답장:** subtype `file_share` 답장은 무시된다(`REPLY_SUBTYPES`는 `thread_broadcast`만).

리뷰 3 (사용자 결정: 재시도 장치의 가장자리는 덧대지 않는다. 모두 드문 순간의 처리 지연이고 하루 한 번 루틴 `catch_up`이 받는다):
- **연결 때 훑기의 `auth.test` 실패:** 훑기 맨 앞 `auth.test`가 일시적 오류로 실패하면 retry가 켜지지 않는다. 다음 실시간 이벤트나 `catch_up`이 받는다.
- **LLM 전 예외도 접힘:** LLM 전 단계의 OSError·TimeoutError도 `parked`로 접힌다. 원리상 "LLM을 부른 뒤에만 접는다"가 맞는 규칙이고, 다음에 손볼 때 이 규칙으로 바꾼다.
- **영구로 분류되는 일시 오류:** `bad-response`, `http-408` 등이 `SlackError.transient`에서 영구 오류로 분류된다.
- **LLM 뒤 lock refresh 없음:** LLM 뒤 `_apply` 전에 lock을 refresh하지 않는다(항목마다 refresh는 함). brain scan이 아주 크면 TTL이 지날 수 있다.
- **동기화 전 보고:** 보고 JSON이 아직 이 기기에 동기화되지 않았으면 답장을 skipped-other(보고 스레드 아님)로 판정해 봇이 다시 보지 않는다(리뷰 전부터 있던 것). `catch_up`이 받는다.
