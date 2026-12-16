# 회사용 메신저 NAVER WORKS 채널 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `messenger.type: "works"`로 회사용 루틴의 보고·질문을 Works 채널에 보내고, 상주 봇이 30초 폴링으로 보고 스레드 답장과 질문 번호 답을 받아 Slack 때와 같은 결과로 반영한다. Slack 동작과 테스트는 그대로다.

**Architecture:** 답장 처리 순서(`bot.process_reply`)는 공통으로 두고, 메신저마다 다른 일(처리 표시·완료 표시·스레드 읽기·안내 글)은 연결부(`Link`)로 뺀다. Slack 연결부는 지금 동작을 그대로 옮긴 것이다. Works 쪽은 다섯 모듈이다. 메시지 모양(`works_msg`), HTTP와 호출 상한(`works_api`), 보내기(`works`), 연결부와 폴링(`works_link`), 명령과 doctor(`works_cli`). 상주 봇은 `Bot`을 이어받은 `WorksBot`이 30초마다 한 바퀴 읽는다.

**Tech Stack:** Python 3.9 표준 라이브러리만(`urllib.request`, `json`, `subprocess`로 `/usr/bin/security`). Works에는 pydeps가 필요 없다. 테스트는 pytest이고, 네트워크 없이 가짜 opener(`tests/fake_works.py`)를 쓴다.

**Spec:** `docs/superpowers/specs/2026-12-16-works-messenger-design.md`(이하 "설계"). 호출 모양 기준은 meat-ball `origin/main`의 `test/fake-works.ts`, `src/works/{api,msg,send,collect}.ts`, `src/msgr/key.ts`(`git -C ~/Desktop/work/ai/meat-ball show origin/main:<경로>`)이다. 참고만 하고 옮겨 적지 않는다.

## Global Constraints

- 2-0·2b Global Constraints 전부: 3.9 표준 라이브러리, `from __future__ import annotations`, 파일 변경은 `sb.fsio`, 노트 변경은 `NoteStore`로만, `state/`는 루틴과 봇만 쓴다.
- **개인 저장소다.** 토큰, 채널 ID, 사용자 ID, 사내 주소를 코드·테스트·문서·커밋에 넣지 않는다. 테스트 값은 `CH`, `UME`, `USB`, `https://works.example.invalid/v1.0/`처럼 지어낸 값만 쓴다.
- **로그:** 본문, 토큰, 방 ID를 남기지 않는다. 호출 종류, 상태 코드, 걸린 시간, `ratelimit-remaining`, 메시지 키의 messageId만 남긴다.
- **Slack 테스트(`tests/test_bot.py`, `tests/test_slack.py`)는 고치지 않는다.** 예외는 Task 5 Step 1의 한 줄(applied 경로 도우미)뿐이고, PR에 그 이유를 적는다.
- 설계가 정한 값:
  - `POLL_INTERVAL = 30`초
  - 프로세스마다 60초 이동 창에 `PER_WINDOW = 20`회, 폴링은 `SEND_RESERVE = 2`회를 남긴다
  - 한 바퀴 호출 상한은 최상위 1 + 스레드 `ROUND_THREADS = 3`
  - 커서 여유 `MARGIN = 2`초, 처리 표시를 단 뒤 다시 읽기까지 `SETTLE = 2.0`초
  - 처리 표시 무효 `STALE = 600`초, 최근 글 창 `HOT = 600`초
  - 보내기 상한 `WORKS_MAX = 2000` 코드 포인트(escape 뒤), HTTP 한 번 `HTTP_TIMEOUT = 10`초
  - 결과 불명 조회 창: 보낸 시각 −1초 ~ +120초
- Keychain 서비스는 `dev.second-brain.<purpose>.works-msg`, 계정은 `second-brain`이다.
- 기기 로컬 파일은 `sb.state.local_dir(cfg, sb_home)` 아래에 둔다. 커서는 `works-cursors.json`, 고장 기록은 `works-fault.json`이다.
- 글 모양(정확히 이대로):
  - 멘션 머리: `<@{user}>` 한 줄. escape를 마친 뒤 붙인다.
  - 처리 표시: `처리 중 · {device} · {reply_id}`. 멘션하지 않는다.
  - 완료 줄: 되짚는 글의 마지막 줄 `반영함 · {reply_id}`. 반영하지 않은 안내(번호를 못 읽음, 이미 처리됨)는 `확인함 · {reply_id}`다(**계획의 판단**, 설계 6.6을 넓힘).
  - 질문 글: 설계 6.4 예시와 같다. 다시 묻기는 `아직 답 없음 · 1. 내리기  2. 유지`(선택지 줄은 질문의 options에서 만든다).
- 커밋 메시지는 한국어 `feat:`·`refactor:`·`docs:`로 시작하고, 끝에 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`를 붙인다.

## Review Focus

1. **같은 초 안의 글.** 사용자 답장, 우리 처리 표시, 다른 기기의 표시가 같은 `createdTime` 초에 오는 경우다. 커서 (초, messageId)와 "지금 − 2초" 확정 규칙으로 빠지거나 두 번 나오는 글이 없어야 한다. → Task 8 `test_same_second_messages_neither_lost_nor_repeated`
2. **표시를 단 기기가 죽음.** A가 처리 표시만 달고 죽으면, B는 10분 동안 손대지 않고 10분이 지나면 처리한다. → Task 6 `test_stale_marker_is_taken_over`
3. **escape로 길어지는 보고.** 제목에 `<`·`&`가 많으면 escape 뒤 2,000을 넘는다. 조각마다 escape 뒤 2,000 안이어야 하고, 멘션 머리까지 넣어도 넘지 않아야 한다. → Task 1 `test_split_counts_escaped_length`, Task 3 `test_mentioned_chunks_fit_with_head`
4. **토큰이 없거나 계속 401.** 봇이 재시작을 되풀이하지 않고(`main` 0으로 끝냄), 세션 시작 경고와 doctor에 나와야 한다. 고친 뒤 첫 성공 호출에서 경고가 사라져야 한다. → Task 2 `test_fault_recorded_and_cleared`, Task 10 `test_session_start_warns_on_fault`
5. **보고 스레드 방을 모름.** 요약은 갔는데 본문 보내기가 실패해 `thread_rooms`가 비었을 때다. 사용자 첫 답장 뒤 채널을 원글 시각으로 읽어 방을 찾아야 한다. → Task 6 `test_room_resolved_from_channel_when_unknown`

---

### Task 0: 작업 환경

**Files:** 없음. `.venv`는 커밋하지 않는다(`.gitignore` 확인).

- [ ] **Step 1:** `cd ~/Desktop/personal/ai/second-brain && python3 -m venv .venv && .venv/bin/pip install -q pytest`
- [ ] **Step 2:** `.venv/bin/python -m pytest -q`. Expected: 전부 PASS. 실패가 있으면 그 목록을 적어 두고, 이 계획 때문에 생긴 실패와 구분한다.
- [ ] **Step 3:** `git status --short`에 `.venv`가 나오지 않는지 확인한다. 나오면 `.gitignore`에 `.venv/`를 더하고 Task 1 커밋에 넣는다.

---

### Task 1: Works 메시지 모양 (`works_msg`)

**Files:**
- Create: `src/sb/messenger/works_msg.py`
- Test: `tests/test_works_msg.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class WMsg: room: str; id: int; sec: int; key: str; sender_id: Optional[str]; sender_type: Optional[str]; type: Optional[str]; status: Optional[str]; content: str; thread_room: Optional[str]`
  - `escape(s) -> str`(`&`→`&amp;`, `<`→`&lt;`, `>`→`&gt;`), `unescape(s) -> str`, `works_len(s) -> int`(escape 뒤 코드 포인트)
  - `works_key(sec: int, room: str, id: int) -> str`는 `W:<sec 10자리>:<room>:<id 10자리 0 채움>`이다. room에 `:`가 있으면 ValueError.
  - `parse_key(key) -> Optional[Tuple[int, str, int]]`
  - `time_sec(created: object) -> Optional[int]`, `base_time(sec) -> str`(`YYYY-MM-DDTHH:MM:SS+09:00`)
  - `read_msg(m: dict, room: str) -> Optional[WMsg]`: messageId가 숫자 문자열이나 정수가 아니거나 시각이 없으면 None. `sender_type`은 소문자다. `content`는 `unescape`한 값이다.
  - `split_chunks(text: str, max_len: int = WORKS_MAX, head_room: int = 0) -> List[str]`: 줄 경계에서 자르고, 한 줄이 넘으면 코드 포인트로 자른다. 조각이 둘 이상이면 각 조각 머리에 `(k/n)\n`을 붙인다. 경계의 빈 줄은 버린다. `head_room`은 조각마다 더 붙일 글(멘션 머리)의 escape 뒤 길이다.
  - `to_plain(markdown: str) -> str`: 보고 노트가 쓰는 문법만 바꾼다. `# x`→`■ x`, `## x`/`### x`→`[x]`, `- x`→`· x`, `[[x]]`→`「x」`. 나머지 줄은 그대로다.
  - `WORKS_MAX = 2000`

- [ ] **Step 1: 실패하는 테스트**

```python
def test_key_roundtrip():
    k = works_key(1765850000, "thr1", 7)
    assert k == "W:1765850000:thr1:0000000007"
    assert parse_key(k) == (1765850000, "thr1", 7)
    assert parse_key("1700.0001") is None
    with pytest.raises(ValueError):
        works_key(1, "a:b", 1)

def test_read_msg_normalizes():
    m = {"channelId": "CH", "messageId": "3", "messageType": "NORMAL", "sender": {"id": "UME", "type": "USER"},
         "content": "a &lt;b&gt;", "createdTime": "2026-12-16T10:00:05+09:00", "threadChannelId": "thr1"}
    w = read_msg(m, "CH")
    assert (w.id, w.sender_type, w.content, w.thread_room) == (3, "user", "a <b>", "thr1")
    assert w.sec == time_sec("2026-12-16T10:00:05+09:00") and w.key == works_key(w.sec, "CH", 3)
    assert read_msg({**m, "messageId": "x"}, "CH") is None
    assert base_time(w.sec) == "2026-12-16T10:00:05+09:00"

def test_split_counts_escaped_length():
    text = "\n".join(["<&>" * 100] * 20)          # escape 전 6,000자, escape 뒤 26,000자
    parts = split_chunks(text, head_room=12)
    assert len(parts) > 1 and all(works_len(p) + 12 <= 2000 for p in parts)
    assert parts[0].startswith(f"(1/{len(parts)})\n")
    assert split_chunks("짧음") == ["짧음"]

def test_to_plain_report_syntax():
    md = "# 2026-12-16 보고 (회사)\n\n## 단기기억\n### 교훈\n1. [[노트]] — 이유\n- 기기 m"
    assert to_plain(md) == "■ 2026-12-16 보고 (회사)\n\n[단기기억]\n[교훈]\n1. 「노트」 — 이유\n· 기기 m"
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_works_msg.py -q`. Expected: ImportError.
- [ ] **Step 3:** 위 Interfaces대로 구현한다. `split_chunks`는 meat-ball `splitChunks`처럼 자릿수(1–6)를 늘려 가며 `(k/n)` 머리 길이를 맞춘다.
- [ ] **Step 4:** 같은 명령. Expected: PASS
- [ ] **Step 5:** `git add src/sb/messenger/works_msg.py tests/test_works_msg.py && git commit -m "feat: Works 메시지 키·escape·조각·글자 변환"`

---

### Task 2: 가짜 Works와 Works 클라이언트 (`works_api`)

**Files:**
- Create: `tests/fake_works.py`, `src/sb/messenger/works_api.py`
- Test: `tests/test_works_api.py`

**Interfaces:**
- Consumes: Task 1 `read_msg`, `base_time`
- Produces (`works_api`):
  - `class WorksError(MessengerError)`: `op: str`, `kind: str`, `status: Optional[int]`, `sent: str`(`"no"`|`"maybe"`), `retry_after: Optional[float]`
    - `kind`는 다음 중 하나다. `auth`(401), `scope`(403), `gone`(404/410), `ratelimited`(429), `server`(5xx), `rejected`(400·그 밖의 4xx·3xx), `network`, `budget`, `no-token`, `wrong-sender`, `bad-response`.
    - `.transient`: kind ∈ {ratelimited, server, network, budget}
    - `.fault`: kind ∈ {auth, scope, no-token, wrong-sender}
    - 문구에 토큰, 본문, 방 ID를 넣지 않는다.
  - `works_service(purpose) -> str`
  - `read_token(service, run=subprocess.run) -> str`: `slack.read_token`과 같은 security 호출이다. 없으면 `WorksError(kind="no-token")`.
  - `class WorksApi(base: str, token_reader: Callable[[], str], *, opener=None, clock=time.monotonic, sleep=time.sleep, log=None, on_fault: Optional[Callable[[Optional[WorksError]], None]] = None)`
    - `list(room, *, base_sec: Optional[int] = None, cursor: Optional[str] = None, count: int = 100, wait: bool = True) -> Tuple[List[dict], Optional[str]]`
    - `post(channel, content) -> dict`
    - `reply(channel, parent_id: int, content) -> dict`
    - `members(channel) -> List[dict]`(모든 페이지)
    - `content`는 이미 escape된 글이다.
  - `record_fault(cfg, err: WorksError, now: datetime, sb_home=SB_HOME)`: `{kind, status, first, last}`. first는 유지한다.
  - `clear_fault(cfg, sb_home)`, `read_fault(cfg, sb_home) -> Optional[dict]`
  - `fault_warning(cfg, sb_home) -> Optional[str]`: `second-brain: Works 메신저가 끊겼습니다({kind or status}, {first의 M/D}부터). sb bot doctor로 확인하세요.`
- Produces (`tests/fake_works.py`):
  - `FakeWorks(channel="CH", user="UME", sender="USB", token="pat-fake", now=None)`. now는 epoch 초를 돌려주는 함수이고, 기본은 고정값에 `advance(s)`로 민다.
  - `.base`: `https://works.example.invalid/v1.0/`
  - `.api`: 진짜 `WorksApi`가 이 opener를 쓴다. clock은 `fake.now`, sleep은 `fake.advance`다.
  - `.says(content, thread: Optional[int] = None, sender="UME", sec=None, type="NORMAL") -> dict`: 저장한 메시지
  - `.room(room) -> List[dict]`, `.sent() -> List[dict]`(sender 글), `.thread_room_of(parent_id) -> Optional[str]`
  - `.next_status(op, status, headers=None)`, `.drop_after_create(op)`(저장 뒤 연결 끊김 = URLError), `.post_sender`(응답 작성자를 바꿈)
  - `.calls: List[Tuple[str, str]]`(op, room), `.received: List[str]`(받은 content 원문, escape된 채)
  - 동작은 meat-ball 가짜와 같다.
    - 방마다 messageId는 1부터 센다. `createdTime`은 초 단위 `+09:00`이다.
    - `baseTime`은 그 시각을 포함한다. asc로 정렬하고 `count`만큼 준다. 마지막 페이지의 `nextCursor`는 null이다.
    - 스레드 답글이 원글에 `threadChannelId`를 만들고, 답글 응답의 `channelId`는 스레드 방이다.
    - 받은 content는 unescape해 저장한다. `<@X>`는 `@이름X`로 바꿔 저장한다.
    - 2xx가 아니면 `urllib.error.HTTPError`를 던진다. 헤더 `Retry-After`, `ratelimit-reset`, `ratelimit-remaining`을 준다.

- [ ] **Step 1: 실패하는 테스트**

```python
def test_list_pages_and_post_reply(fake):
    p = fake.says("원글", sender="USB")
    r = fake.api.reply("CH", int(p["messageId"]), "답")
    assert r["channelId"] == fake.thread_room_of(int(p["messageId"]))
    msgs, nxt = fake.api.list("CH", base_sec=0, count=1)
    assert len(msgs) == 1 and msgs[0]["threadChannelId"] == r["channelId"] and nxt is None

def test_rate_window_reserves_for_send(fake):
    for _ in range(18):
        fake.api.list("CH", base_sec=0, wait=False)
    with pytest.raises(WorksError) as e:
        fake.api.list("CH", base_sec=0, wait=False)       # 20 - 2 = 18까지
    assert e.value.kind == "budget" and e.value.transient
    fake.api.post("CH", "보내기는 남은 2회를 쓴다")           # 대기 없이 성공

def test_429_pauses_then_retries(fake):
    fake.next_status("list", 429, {"Retry-After": "3", "ratelimit-reset": "5"})
    t0 = fake.now()
    fake.api.list("CH", base_sec=0)
    assert fake.now() - t0 >= 5                          # max(Retry-After, reset, 1)

def test_post_maybe_on_drop_and_5xx(fake):
    fake.drop_after_create("post")
    with pytest.raises(WorksError) as e:
        fake.api.post("CH", "x")
    assert (e.value.sent, e.value.kind) == ("maybe", "network")
    fake.next_status("list", 500)
    with pytest.raises(WorksError) as e:
        fake.api.list("CH", base_sec=0)
    assert e.value.sent == "no"

def test_401_rereads_token_once(fake):
    tokens = iter(["old", "pat-fake"])
    api = WorksApi(fake.base, lambda: next(tokens), opener=fake.http, clock=fake.now, sleep=fake.advance)
    api.list("CH", base_sec=0)                            # 첫 401 뒤 다시 읽어 성공

def test_redirect_is_error(fake):
    fake.next_status("list", 302, {"Location": "https://elsewhere.invalid/"})
    with pytest.raises(WorksError) as e:
        fake.api.list("CH", base_sec=0)
    assert e.value.kind == "rejected"

def test_fault_recorded_and_cleared(fake, cfg, sb_home):
    seen = []
    api = WorksApi(fake.base, lambda: "bad", opener=fake.http, clock=fake.now, sleep=fake.advance,
                   on_fault=lambda e: record_fault(cfg, e, NOW, sb_home) if e else clear_fault(cfg, sb_home))
    with pytest.raises(WorksError):
        api.list("CH", base_sec=0)
    assert read_fault(cfg, sb_home)["kind"] == "auth"
    assert "Works 메신저가 끊겼습니다(auth" in fault_warning(cfg, sb_home)
    good = WorksApi(fake.base, lambda: "pat-fake", opener=fake.http, clock=fake.now, sleep=fake.advance,
                    on_fault=lambda e: record_fault(cfg, e, NOW, sb_home) if e else clear_fault(cfg, sb_home))
    good.list("CH", base_sec=0)
    assert read_fault(cfg, sb_home) is None

def test_error_text_has_no_secrets(fake):
    fake.next_status("post", 400)
    with pytest.raises(WorksError) as e:
        fake.api.post("CH", "비밀 본문")
    assert "비밀 본문" not in str(e.value) and "pat-fake" not in str(e.value) and "CH" not in str(e.value)
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_works_api.py -q`. Expected: ImportError
- [ ] **Step 3:** `tests/fake_works.py`를 만든다. 모양은 `tests/fake_slack.py`의 `_Resp`·opener를 본뜨고, 동작은 위 Interfaces와 같다.
- [ ] **Step 4:** `works_api.py`를 구현한다.
  - opener 기본값은 `urllib.request.build_opener`에 리다이렉트를 따르지 않는 handler를 넣은 것이다.
  - 응답은 4 MiB까지만 읽는다.
  - 상한은 `collections.deque`에 넣은 clock 시각으로 센다. `wait=False`면 남은 칸이 `SEND_RESERVE` 이하일 때 `budget` 오류를 낸다. 보내기는 칸이 빌 때까지 sleep한다.
  - 429가 오면 `pausedUntil`까지 모든 호출이 sleep한 뒤 같은 호출을 다시 한다.
  - 401이 오면 token_reader를 한 번 더 부르고 다시 한다.
  - `on_fault`는 fault 종류일 때 오류를 넘겨 부르고, 성공하면 None으로 부른다.
- [ ] **Step 5:** 같은 명령. Expected: PASS
- [ ] **Step 6:** `git add tests/fake_works.py src/sb/messenger/works_api.py tests/test_works_api.py && git commit -m "feat: Works 클라이언트 — 호출 상한·429·결과 불명·고장 기록"`

---

### Task 3: Works 보내기 (`WorksMessenger`)

**Files:**
- Create: `src/sb/messenger/works.py`
- Modify: `src/sb/messenger/__init__.py`(`get_messenger`에 `"works"`)
- Test: `tests/test_works.py`

**Interfaces:**
- Consumes: Task 1, Task 2
- Produces:
  - `class WorksMessenger(cfg, api: Optional[WorksApi] = None, *, sb_home=SB_HOME, wallclock: Callable[[], float] = time.time)`
    - 설정 칸 `base`, `channel`, `user`, `sender` 중 하나라도 없거나 `user == sender`면 MessengerError.
    - api가 없으면 `WorksApi(base, lambda: read_token(works_service(purpose)), on_fault=…record/clear_fault…)`.
    - 속성: `user`, `sender`, `api`, `thread_rooms: Dict[str, str]`
  - `channel() -> str`(설정값, 호출 없음)
  - `send_text(text, thread: Optional[str] = None, mention: bool = True) -> str`
    - thread는 원글 키다. 돌려주는 값은 첫 조각의 키다.
    - 스레드 답글이면 응답의 `channelId`를 `thread_rooms[thread]`에 넣는다.
  - `send_file(path, comment="", thread=None) -> str`
    - thread가 없으면 MessengerError.
    - `to_plain(본문)`을 멘션 없이 조각내 스레드에 보낸다. 첫 조각의 키를 돌려준다.
  - `ask(q, thread=None) -> str`: thread를 무시하고 채널 최상위에 보낸다. 글 모양은 설계 6.4와 같다.
  - `reask(q, ref: str) -> Optional[str]`: ref 글의 스레드에 `아직 답 없음 · …` 답글(멘션)을 단다. 스레드 방 ID를 돌려준다.
  - `thread_room(ref) -> Optional[str]`
  - `choices_line(q) -> str`: `1. 내리기  2. 유지`
  - 보낸 글의 키는 `works_key(time_sec(resp.createdTime), resp.channelId, int(resp.messageId))`다.
  - 응답 `sender.id != sender`면 `self.blocked = True`로 두고 `WorksError(kind="wrong-sender")`를 낸다(on_fault로 기록). blocked이면 그 뒤 보내기는 호출 없이 같은 오류다.
  - 결과 불명(`sent == "maybe"`)이면 그 방(최상위는 채널, 스레드는 `thread_rooms`에 있을 때만)을 보낸 시각 −1초부터 읽어, +120초 안에 있는 sender 글 중 본문이 같은 글을 찾는다. 본문은 `unescape` 뒤 멘션 머리 줄을 빼고 비교한다. 있으면 그 키를 쓰고, 없으면 원래 오류를 다시 낸다.
    - **계획의 판단:** 설계 6.4는 HMAC 지문을 쓰라고 했다. 하지만 조회는 같은 프로세스 안에서 곧바로 하므로 본문을 메모리에서 직접 비교한다. 비밀 키 파일이 필요 없어진다.

- [ ] **Step 1: 실패하는 테스트**

```python
def test_send_text_mentions_and_returns_key(m, fake):
    key = m.send_text("📒 보고")
    msg = fake.room("CH")[-1]
    assert msg["content"] == "@이름UME\n📒 보고" and parse_key(key)[2] == int(msg["messageId"])

def test_mentioned_chunks_fit_with_head(m, fake):
    parent = m.send_text("요약")
    m.send_text("\n".join(["<&>" * 90] * 30), thread=parent)
    room = m.thread_room(parent)
    assert all(len(raw) <= 2000 for raw in fake.received[1:])              # 받은 원문(escape 뒤, 멘션 토큰 포함)
    assert all(c["content"].startswith("@이름UME\n(") for c in fake.room(room))

def test_send_file_plain_unmentioned(m, fake, tmp_path):
    p = tmp_path / "r.md"; p.write_text("# 보고\n1. [[노트]] — 이유\n", encoding="utf-8")
    parent = m.send_text("요약")
    m.send_file(p, thread=parent)
    body = fake.room(m.thread_room(parent))[0]["content"]
    assert body == "■ 보고\n1. 「노트」 — 이유" and "@" not in body

def test_ask_top_level_with_numbers(m, fake):
    q = Question("demote-20261217-ab12", "demote", "「노트」를 내릴까요?", (("demote", "내리기"), ("keep", "유지")))
    ref = m.ask(q, thread="W:0000000001:CH:0000000001")
    msg = fake.room("CH")[-1]
    assert "threadChannelId" not in msg and "[질문 demote-20261217-ab12]" in msg["content"]
    assert "1. 내리기  2. 유지" in msg["content"]
    room = m.reask(q, ref)
    assert fake.room(room)[-1]["content"] == "@이름UME\n아직 답 없음 · 1. 내리기  2. 유지"

def test_maybe_resolved_by_lookup(m, fake):
    fake.drop_after_create("post")
    key = m.send_text("보고")
    assert parse_key(key)[2] == int(fake.room("CH")[-1]["messageId"])
    assert len(fake.sent()) == 1                            # 다시 보내지 않았다

def test_wrong_sender_blocks(m, fake):
    fake.post_sender = "UOTHER"
    with pytest.raises(WorksError) as e:
        m.send_text("x")
    assert e.value.kind == "wrong-sender"
    n = len(fake.calls)
    with pytest.raises(WorksError):
        m.send_text("y")
    assert len(fake.calls) == n

@pytest.mark.parametrize("conf", [{}, {"user": "U", "sender": "U"}])
def test_bad_config(conf, cfg_with):
    with pytest.raises(MessengerError):
        WorksMessenger(cfg_with({"type": "works", "base": "b", "channel": "c", **conf}))

def test_get_messenger_works(cfg_with, monkeypatch):
    monkeypatch.setattr("sb.messenger.works.read_token", lambda s: "t")
    assert type(get_messenger(cfg_with(WORKS_CONF))).__name__ == "WorksMessenger"
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_works.py -q`. Expected: ImportError
- [ ] **Step 3:** 구현한다. 순서는 본문 → `escape` → 멘션 머리 → `split_chunks(head_room=works_len("<@user>\n"))`이다. 멘션 토큰은 escape하지 않는다. `get_messenger`는 slack처럼 `importlib`으로 불러온다.
- [ ] **Step 4:** 같은 명령과 `tests/test_messenger.py`. Expected: PASS
- [ ] **Step 5:** `git add src/sb/messenger/works.py src/sb/messenger/__init__.py tests/test_works.py && git commit -m "feat: Works 보내기 — 멘션·조각·본문 글·번호 질문·다시 묻기·결과 불명 조회"`

---

### Task 4: 보고 스레드 방과 질문 글 기록 (루틴)

**Files:**
- Modify: `src/sb/report.py`(`Report.__init__`, `_save`, `add_message_ref`, 새 `thread_room_of`)
- Modify: `src/sb/messenger/__init__.py`(질문 ref 함수 셋)
- Modify: `src/sb/routine.py:463-566`(`_finish`, `_send_questions`)
- Test: `tests/test_report.py`, `tests/test_routine.py`(새 테스트만 더한다)

**Interfaces:**
- Consumes: Task 3 `thread_room`, `reask`
- Produces:
  - `Report.thread_rooms: Dict[str, str]`(JSON `thread_rooms`, 없으면 {})
  - `Report.add_message_ref(ref, thread_room: Optional[str] = None)`
  - `report.thread_room_of(cfg, ref) -> Optional[str]`
  - `set_question_ref(cfg, qid, ref: Optional[str] = None, thread_room: Optional[str] = None) -> None`: 준 값만 덮어쓴다(질문 파일 `message_ref`, `thread_room`).
  - `question_ref(cfg, qid) -> Tuple[Optional[str], Optional[str]]`
  - `find_question_by_ref(cfg, ref) -> Optional[Question]`(status와 상관없이 찾는다)
  - 루틴 동작:
    - `_finish`는 `send_file` 뒤 `getattr(messenger, "thread_room", None)`이 있으면 그 값을 `add_message_ref(ref, room)`에 넘긴다.
    - `_send_questions`는 ask가 돌려준 ref를 `set_question_ref`로 적는다.
    - 질문에 이미 ref가 있고 messenger에 `reask`가 있으면 ask 대신 `reask(q, ref)`를 부르고, 돌려받은 방을 적는다.
    - Slack은 `reask`가 없으므로 지금과 같다.

- [ ] **Step 1: 실패하는 테스트**

```python
# test_report.py
def test_thread_rooms_saved_and_found(cfg):
    r = Report(cfg, "2026-12-16", "d", "run")
    r.add_message_ref("W:1:CH:1", "thr1")
    assert Report(cfg, "2026-12-16", None, None).thread_rooms == {"W:1:CH:1": "thr1"}
    assert thread_room_of(cfg, "W:1:CH:1") == "thr1" and thread_room_of(cfg, "W:9:CH:9") is None

# test_routine.py — 가짜 Works 위의 WorksMessenger로 run()
def test_works_report_records_thread_room(works_world):
    run_routine(works_world)
    data = read_json(reports_dir(works_world.cfg) / f"{TODAY}.json")
    (ref,) = data["message_refs"]
    assert data["thread_rooms"][ref] == works_world.fake.thread_room_of(parse_key(ref)[2])

def test_works_question_asked_once_then_reasked_in_thread(works_world):
    q = demote_question()
    run_routine(works_world, questions=[q])
    ref, _ = question_ref(works_world.cfg, q.qid)
    top_level = len(works_world.fake.room("CH"))
    run_routine(works_world, next_day=True)                    # 답 없음
    assert len(works_world.fake.room("CH")) == top_level + 1   # 보고 요약만 늘었다
    _, room = question_ref(works_world.cfg, q.qid)
    assert works_world.fake.room(room)[-1]["content"].endswith("아직 답 없음 · 1. 내리기  2. 유지")

def test_slack_questions_unchanged(world):                       # 기존 Slack 흐름: 매일 새로 묻고 ref를 적는다
    ...  # 기존 test_routine의 질문 재전송 테스트를 그대로 두고, 질문 파일에 message_ref가 생겼는지만 더 본다
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_report.py tests/test_routine.py -q`. Expected: 새 테스트 FAIL
- [ ] **Step 3:** 구현한다. `test_slack_questions_unchanged`는 기존 Slack 질문 테스트 하나를 골라 `question_ref(...)[0]`가 그 ts인지 보는 assert 한 줄로 쓴다.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q`. Expected: 전부 PASS
- [ ] **Step 5:** `git commit -am "feat: 보고 스레드 방·질문 글 ref 기록, Works 질문은 같은 스레드에 다시 묻기"`

---

### Task 5: 연결부 리팩터링 (Slack 동작 그대로)

**Files:**
- Create: `src/sb/link.py`
- Modify: `src/sb/bot.py`(`Reply`를 옮겨 다시 내보냄, `Env.link`, `process_reply`, `_attempt`, `_finish`, `sweep`, `try_reply`, 상태 이름, `applied_path`)
- Modify: `tests/test_bot.py:110`(한 줄. `applied_rows`가 `bot.applied_path(w.cfg)`를 읽게 한다. PR에 이유를 적는다)

**Interfaces:**
- Produces (`sb.link`):
  - `Reply`(bot.py의 dataclass를 그대로 옮긴다. `bot.Reply`는 import로 남긴다)
  - `class Link(Protocol)`:
    - `claim_when: str`(`"early"`|`"late"`)
    - `claim(reply) -> bool`: 내 것인가
    - `unclaim(reply) -> None`
    - `finish(reply, text: str, *, repaired: bool) -> None`: 완료 표시와 되짚기
    - `notice(reply, text) -> None`: 안내. 실패하면 로그만 남긴다
    - `pending(parent_ref: str) -> List[Reply]`: 그 보고 스레드의 완료 표시 없는 사용자 답장
  - `class SlackLink(api, user: str, log)`: 지금 `_react`·`_unreact`·`_finish`·`_notice`·`_replies`+`pending_replies`의 동작을 그대로 옮긴다. `auth.test`는 첫 `pending` 때 한 번 부른다.
- Produces (`sb.bot`):
  - `Env.link: Optional[Link] = None`. None이면 `link_of(env)`가 `SlackLink(env.api, …)`를 만든다. 기존 테스트의 `Env(api=…)`가 그대로 돈다.
  - `RETRY_STATES = ("skipped-access", "skipped-busy", "messenger-transient")`, `PARK_STATES = ("llm-failed", "messenger-error")`
  - `try_reply`는 `MessengerError`를 잡는다. `getattr(e, "transient", False)`로 둘 중 하나를 고른다.
  - `applied_path(cfg)`는 `state/messenger/applied.jsonl`이다. `applied_rows`는 새 경로와 옛 경로(`state/slack/applied.jsonl`)를 둘 다 읽어 합친다. 쓰기는 새 경로만 한다.
  - `process_reply`·`_attempt`는 claim 시점에 따라 둘로 나뉜다.
    - `early`(Slack): 지금과 같다.
    - `late`: 처음 claim하지 않는다. lock 안에서 applied.jsonl을 다시 본 뒤, `interpret` 바로 앞에서 `link.claim`을 부른다. False면 `skipped-other`이고 lock을 푼다.
    - repaired일 때는 claim 없이 `finish(repaired=True)`를 부른다.

- [ ] **Step 1:** `tests/test_bot.py:110`의 경로를 `bot.applied_path(w.cfg)`로 바꾸고 `tests/test_link.py`를 더한다.

```python
def test_applied_moves_but_old_rows_count(world):
    assert bot.applied_path(world.cfg) == state_dir(world.cfg) / "messenger" / "applied.jsonl"
    old = state_dir(world.cfg) / "slack" / "applied.jsonl"
    append_jsonl(old, {"v": 1, "reply_ts": world.reply_ts, "thread_ts": world.parent, "summary": "s"})
    assert bot.process_reply(bot_env(world), reply_of(world)) == "repaired"   # 옛 줄을 반영한 것으로 본다
    assert not bot.applied_path(world.cfg).exists()                          # 새 줄을 쓰지 않았다

def test_try_reply_generic_messenger_error(world):
    class L(SlackLink):
        def claim(self, reply): raise WorksError("post", "server", 503, "no")
    env = bot_env(world); env.link = L(env.api, ME, env.log)
    assert bot.try_reply(env, reply_of(world)) == "messenger-transient"
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_link.py tests/test_bot.py -q`. Expected: test_link FAIL, test_bot PASS
- [ ] **Step 3:** 리팩터링한다. `handle_action`(버튼)은 Slack 전용으로 두고, 안에서 `_notice` 대신 `link_of(env).notice`를 쓴다. `catch_up`은 이 Task에서 고치지 않는다.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q`. Expected: 전부 PASS. test_bot의 다른 줄은 바뀌지 않았다(`git diff --stat tests/test_bot.py`는 1줄).
- [ ] **Step 5:** `git add -A src/sb/link.py src/sb/bot.py tests/test_bot.py tests/test_link.py && git commit -m "refactor: 봇 답장 처리를 공통 흐름 + 메신저 연결부로 나눔 (Slack 동작 그대로)"`

---

### Task 6: Works 연결부 — 처리 표시·완료 표시·보고 답장

**Files:**
- Create: `src/sb/messenger/works_link.py`(이 Task는 `WorksLink`만)
- Modify: `src/sb/bot.py`(`catch_up`이 Works도 처리)
- Test: `tests/test_works_link.py`

**Interfaces:**
- Consumes: Task 3 `WorksMessenger`, Task 4 `thread_room_of`, Task 5 `Link`, `Reply`
- Produces:
  - `class WorksLink(messenger: WorksMessenger, cfg, *, device: str, sleep=time.sleep, wallclock=time.time, sb_home=SB_HOME, log=…)`, `claim_when = "late"`
  - Works에서 Reply의 칸은 이렇게 쓴다.
    - `channel`: 스레드 방
    - `thread_ts`: 원글 키(보고 `message_refs`나 질문 `message_ref`의 값)
    - `ts`: 답장 키
    - `text`: unescape한 글
  - `claim(reply)`
    1. `처리 중 · {device} · {id}`를 원글의 스레드에 단다(멘션 없음).
    2. `SETTLE`만큼 sleep한다.
    3. 그 방을 답장 시각부터 읽어, 같은 id의 **살아 있는 표시**(같은 id의 완료 줄이 없고 `wallclock() - sec < STALE`) 중 (sec, messageId)가 가장 앞선 것이 내 표시인지 본다.
  - `unclaim`: 아무것도 하지 않는다.
  - `finish(reply, text, repaired)`: `text + "\n반영함 · {id}"`를 멘션해서 단다. repaired면 먼저 방을 읽어, 완료 줄이 이미 있으면 달지 않는다.
  - `notice(reply, text)`: `text + "\n확인함 · {id}"`, 멘션
  - `pending(parent_ref)`: 그 방 전체(모든 페이지)에서 sender.id == user, type user, NORMAL, RECALLED 아님, 빈 글 아님인 글 중 완료 줄(반영함·확인함)이 없는 것
  - `room_of(parent_ref) -> Optional[str]`: 다음 순서로 찾는다. 찾으면 로컬 커서 파일의 `rooms` 칸에 적는다.
    1. `messenger.thread_room`
    2. `thread_room_of(cfg, …)`
    3. 로컬 커서 파일 `rooms`
    4. 채널을 원글 시각부터 읽어(count 50, 최대 2쪽) 그 원글의 `threadChannelId`
  - `parse_marker(content) -> Optional[Tuple[str, int]]`, `parse_done(content) -> Optional[int]`
  - `link_for(messenger, cfg, **kw) -> Optional[Link]`: SlackMessenger면 SlackLink, WorksMessenger면 WorksLink, 그 밖은 None
  - `bot.catch_up`: `link_for`가 None이면 지금처럼 `skipped`다. Works면 `Env(link=WorksLink(...))`로 `sweep`을 부른다.

- [ ] **Step 1: 실패하는 테스트** (`works_world`: brain에 보고 1개, FakeWorks에 보고 원글과 본문 답글, 사용자 답장 "1번 제외")

```python
def test_reply_applied_with_marker_then_done(works_world):
    w = works_world
    assert bot.process_reply(works_env(w), works_reply(w)) == "applied"
    texts = [m["content"] for m in w.fake.room(w.room)]
    assert any(t == f"처리 중 · {w.cfg.device} · {w.reply_id}" for t in texts)
    assert texts[-1].startswith("@이름UME\n") and texts[-1].endswith(f"반영함 · {w.reply_id}")
    assert len(applied_rows(w)) == 1

def test_other_live_marker_wins(works_world):
    w = works_world
    w.fake.says(f"처리 중 · other-mac · {w.reply_id}", thread=w.parent_id, sender="USB")
    llm = FakeLlm(EXCLUDE_1)
    assert bot.process_reply(works_env(w, llm), works_reply(w)) == "skipped-other"
    assert llm.calls == 0 and not lock_held(w)

def test_stale_marker_is_taken_over(works_world):
    w = works_world
    w.fake.says(f"처리 중 · dead-mac · {w.reply_id}", thread=w.parent_id, sender="USB", sec=w.fake.now() - 601)
    assert bot.process_reply(works_env(w), works_reply(w)) == "applied"

def test_skipped_access_posts_no_marker(works_world):
    w = works_world
    n = len(w.fake.room(w.room))
    assert bot.process_reply(works_env(w, access=False), works_reply(w)) == "skipped-access"
    assert len(w.fake.room(w.room)) == n

def test_repaired_does_not_repeat_summary(works_world):
    w = works_world
    bot.process_reply(works_env(w), works_reply(w))
    n = len(w.fake.room(w.room))
    assert bot.process_reply(works_env(w), works_reply(w)) == "repaired"
    assert len(w.fake.room(w.room)) == n

def test_pending_skips_done_recalled_and_others(works_world):
    w = works_world
    bot.process_reply(works_env(w), works_reply(w))
    w.fake.says("2번 제외", thread=w.parent_id)
    gone = w.fake.says("3번", thread=w.parent_id); gone["messageStatus"] = "RECALLED"
    w.fake.says("남의 글", thread=w.parent_id, sender="UX")
    assert [r.text for r in works_env(w).link.pending(w.parent_key)] == ["2번 제외"]

def test_room_resolved_from_channel_when_unknown(works_world_no_rooms):
    w = works_world_no_rooms                       # 보고 JSON에 thread_rooms 없음, 사용자가 처음 답함
    assert works_env(w).link.room_of(w.parent_key) == w.fake.thread_room_of(w.parent_id)

def test_catch_up_works(works_world):
    result, _ = run_works_catch_up(works_world)
    assert result.counts == {"applied": 1, "deferred": 0}
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_works_link.py -q`. Expected: ImportError
- [ ] **Step 3:** 구현한다. 처리 표시와 완료 표시는 메신저를 거치지 않는다. `WorksMessenger`의 내부 보내기(`_send(plain, parent_key, mention)`)를 공개 이름 `post_in_thread`로 열어 쓴다.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q`. Expected: 전부 PASS
- [ ] **Step 5:** `git add src/sb/messenger/works_link.py src/sb/messenger/works.py src/sb/bot.py tests/test_works_link.py && git commit -m "feat: Works 연결부 — 처리 중·반영함 표시, 보고 답장 반영, catch_up"`

---

### Task 7: 질문 번호 답

**Files:**
- Modify: `src/sb/messenger/works_link.py`(`question_pending`), `src/sb/bot.py`(`parse_choice`, `handle_answer`, `sweep_questions`, `catch_up`)
- Test: `tests/test_works_link.py`

**Interfaces:**
- Consumes: Task 4 `find_question_by_ref`, `question_ref`, `set_question_ref`, Task 6
- Produces:
  - `parse_choice(text, options) -> Optional[str]`: 앞뒤 공백을 지운 글이 `1..n`이면 그 value, 선택지 label과 똑같으면 그 value, 아니면 None
  - `WorksLink.question_pending(q) -> List[Reply]`: 질문 방(`question_ref`의 room, 없으면 로컬 `rooms`)의 완료 줄 없는 사용자 글. 방을 모르면 []
  - `handle_answer(env, reply) -> str`
    - 결과: `answered`, `unclear`, `already`, `skipped-access`, `skipped-busy`, `skipped-other`, `failed`
    - 순서: 질문 찾기(`find_question_by_ref(reply.thread_ts)`) → 접근 → lock → open인지 → `parse_choice` → claim → `dispatch_answer` → `finish(f"→ {label} ({text})", repaired=False)`
    - 번호를 못 읽으면 `notice("1 또는 2로 답해 주세요")`이고, 안내는 질문의 선택지 수에 맞춘다.
    - open이 아니면 `notice("이미 처리됨")`
    - 처리기가 실패하면 `notice(f"처리하지 못함: …. 다시 답해 주세요")`이고 질문은 open으로 돌아간다(`dispatch_answer`가 한다).
  - `sweep_questions(env, link) -> Tuple[int, int]`: open 질문마다 `question_pending`의 첫 답 하나만 `handle_answer`로 넘긴다. (답한 수, 미룬 수)
  - `catch_up`: Works면 `sweep` 뒤 `sweep_questions`를 부른다. counts에 `"answered"`를 더한다.

- [ ] **Step 1: 실패하는 테스트**

```python
@pytest.mark.parametrize("text,value", [("1", "demote"), (" 2 ", "keep"), ("유지", "keep"), ("3", None), ("음", None)])
def test_parse_choice(text, value):
    assert bot.parse_choice(text, (("demote", "내리기"), ("keep", "유지"))) == value

def test_number_answer_dispatched_once(asked_works):
    w = asked_works                                  # 질문 글 + 사용자 답 "1"
    assert bot.handle_answer(works_env(w), w.answer) == "answered"
    assert w.handled == [("demote",)]
    last = w.fake.room(w.qroom)[-1]["content"]
    assert "→ 내리기 (" in last and last.endswith(f"반영함 · {w.answer_id}")
    assert bot.handle_answer(works_env(w), w.answer) in ("already", "skipped-other")
    assert w.handled == [("demote",)]

def test_unclear_answer_asks_again(asked_works):
    w = asked_works.with_answer("글쎄")
    assert bot.handle_answer(works_env(w), w.answer) == "unclear"
    assert "1 또는 2로 답해 주세요" in w.fake.room(w.qroom)[-1]["content"]
    assert open_questions(w.cfg)

def test_catch_up_answers_before_questions_resent(asked_works):
    result, ctx = run_works_catch_up(asked_works)
    assert result.counts["answered"] == 1 and not open_questions(asked_works.cfg)
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_works_link.py -q -k "choice or answer or questions"`. Expected: FAIL
- [ ] **Step 3:** 구현한다. 접근·lock 안내 문구는 지금 `handle_action`과 같다("다시 눌러" 대신 "다시 답해").
- [ ] **Step 4:** `.venv/bin/python -m pytest -q`. Expected: PASS
- [ ] **Step 5:** `git commit -am "feat: Works 질문 번호 답 — 같은 처리 표시, 결과 글, catch_up에서 처리"`

---

### Task 8: 한 바퀴 폴링 (`WorksPoller`)

**Files:**
- Modify: `src/sb/messenger/works_link.py`(`WorksPoller`)
- Test: `tests/test_works_poll.py`

**Interfaces:**
- Consumes: Task 6 `WorksLink.room_of`, Task 7 `question_ref`, `bot.recent_report_refs`
- Produces:
  - `class WorksPoller(link: WorksLink, cfg, *, wallclock=time.time, sb_home=SB_HOME)`
  - `round(today: str) -> List[Tuple[str, Reply]]`. job 종류는 `"reply"`(보고 방)와 `"answer"`(질문 방)다. 이번 바퀴에 처음 본 사용자 글만 돌려준다.
  - 로컬 커서 파일 `works-cursors.json`: `{"rooms": {원글 키: 방}, "cursors": {방: {"sec", "id", "full", "read_at", "hot_at"}}}`
  - 순서:
    1. 방을 모르는 open 질문이 있으면, 그중 가장 오래된 질문 글 시각부터 채널을 1쪽(count 100) 읽어 `threadChannelId`를 `rooms`에 적는다. 없으면 읽지 않는다.
    2. 후보 방을 모은다. 최근 `CATCH_UP_DAYS` 보고의 방(`room_of`, 채널 읽기 없이 아는 것만)과, 방을 아는 open 질문의 방이다.
    3. 차례대로 정렬해 앞의 `ROUND_THREADS`개를 읽는다. ① `full`이 아님 ② `hot_at`이 `HOT` 안 ③ `read_at`이 오래된 순.
    4. 방마다 커서 `(sec, id)` 뒤의 글을 `baseTime = cursor.sec`로 읽는다(포함이므로 `(sec, id) <= 커서`인 글은 버린다). `sec <= now − MARGIN`인 글만 확정하고, 커서를 마지막 확정 글로 옮긴다. 다음 쪽이 없으면 `full = True`다. 새 커서의 시작은 원글 시각이다.
    5. 우리 글이 들어 있으면 `hot_at`을 지금으로 한다. 사용자 글도 그렇다.
  - 호출은 모두 `wait=False`다. `budget`·일시 오류가 나면 그 방은 커서를 옮기지 않고 바퀴를 끝낸다.

- [ ] **Step 1: 실패하는 테스트**

```python
def test_round_reads_at_most_four(poll_world):
    w = poll_world.with_reports(14).with_open_questions(2)
    w.poller.round(TODAY)
    assert len(w.fake.calls) <= 4 and w.fake.calls[0] == ("list", "CH")

def test_same_second_messages_neither_lost_nor_repeated(poll_world):
    w = poll_world
    s = w.fake.now()
    w.fake.says("1번 제외", thread=w.parent_id, sec=s)
    first = w.poller.round(TODAY)                          # 지금 − 2초 전이라 아직 확정 안 됨
    w.fake.says("2번 제외", thread=w.parent_id, sec=s)
    w.fake.advance(3)
    second = w.poller.round(TODAY)
    third = w.poller.round(TODAY)
    assert [r.text for _, r in first + second + third] == ["1번 제외", "2번 제외"]

def test_question_room_found_from_top_level(poll_world):
    w = poll_world.with_open_questions(1)
    w.fake.says("1", thread=w.question_ids[0])           # 사용자가 답해 스레드 방이 생김
    jobs = w.poller.round(TODAY)
    w.fake.advance(3); jobs += w.poller.round(TODAY)
    assert [(k, r.text) for k, r in jobs] == [("answer", "1")]

def test_every_room_visited_within_minutes(poll_world):
    w = poll_world.with_reports(14)
    for _ in range(10):                                   # 30초 × 10 = 5분
        w.poller.round(TODAY); w.fake.advance(30)
    assert all(c["full"] for c in w.cursors()["cursors"].values())

def test_budget_stops_round_without_moving_cursor(poll_world):
    w = poll_world
    w.fake.says("1번 제외", thread=w.parent_id, sec=w.fake.now() - 10)
    exhaust_budget(w.link.messenger.api)
    assert w.poller.round(TODAY) == []
    w.fake.advance(61)
    assert [r.text for _, r in w.poller.round(TODAY)] == ["1번 제외"]
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_works_poll.py -q`. Expected: FAIL
- [ ] **Step 3:** 구현한다. 커서 파일은 `sb.fsio`의 원자적 쓰기로 바퀴 끝에 한 번 쓴다.
- [ ] **Step 4:** 같은 명령. Expected: PASS
- [ ] **Step 5:** `git add src/sb/messenger/works_link.py tests/test_works_poll.py && git commit -m "feat: Works 30초 한 바퀴 폴링 — 방 커서·차례·호출 상한"`

---

### Task 9: 상주 봇과 설치 (`WorksBot`)

**Files:**
- Modify: `src/sb/bot.py`(`WorksBot`, `main`), `src/sb/install.py:142-162`
- Test: `tests/test_works_bot.py`, `tests/test_install.py`(새 테스트만 더한다)

**Interfaces:**
- Consumes: Task 6–8
- Produces:
  - `class WorksBot(Bot)`. 생성자는 `Bot`과 같지만 app_token이 없다. 더하는 인자는 `poller: Optional[WorksPoller] = None`, `link: Optional[WorksLink] = None`이다. `connect`, `close`, `ack`는 쓰지 않는다.
  - `tick()`(30초마다)
    - 마지막 probe 뒤 `CHECK_INTERVAL`이 지났으면 probe를 쓰고 `_check`를 부른다.
    - 접근 창 안이고 이번에 처음 들어왔으면(`self.active`가 False → True) `_sweep_later()`를 부른다.
    - 접근 창 안이면 `poller.round(today)`의 job을 큐에 넣는다. probe를 쓴 tick이고 `retry`면 `_sweep_later()`를 부른다.
    - 창 밖이면 `active = False`로 두고 읽지 않는다.
  - `env()`는 `Env(link=self.link, …)`다. `_do`에 `"answer"` 종류(`handle_answer`)를 더한다. `"sweep"`은 `sweep` 뒤 `sweep_questions`를 부른다.
  - `run_forever`는 작업 스레드 하나로 돌고 `sleep(POLL_INTERVAL)`한다.
  - `main(["run"])`: 메신저가 works면 `WorksBot`을 쓴다. 토큰이 없거나 설정이 덜 되면(MessengerError) 로그와 `record_fault`를 남기고 0으로 끝낸다.
  - `install._install_agents`: 봇 LaunchAgent를 messenger type이 `slack` 또는 `works`일 때 올린다.

- [ ] **Step 1: 실패하는 테스트**

```python
def test_bot_polls_only_while_accessible(works_bot_world):
    b, w = works_bot_world([Access(OK, "ok"), Access(PENDING, "x")])
    b.tick(); b.drain()
    assert len(applied_rows(w)) == 1                         # 들어올 때 sweep으로 반영
    n = len(w.fake.calls)
    w.clock.advance(seconds=ACCESS_WINDOW + 60); b.tick()     # 마지막 ok 뒤 접근 창이 지남(probe는 PENDING)
    w.clock.advance(seconds=30); b.tick()
    assert len([c for c in w.fake.calls[n:] if c[0] == "list"]) == 0

def test_bot_probe_every_five_minutes(works_bot_world):
    probes = []
    b, w = works_bot_world([Access(OK, "ok")], write_probe=lambda *a: probes.append(1))
    for _ in range(10):
        b.tick(); w.clock.advance(seconds=30)
    assert len(probes) == 1

def test_bot_new_reply_within_one_round(works_bot_world):
    b, w = works_bot_world([Access(OK, "ok")])
    b.tick(); b.drain()
    w.fake.says("2번 제외", thread=w.parent_id); w.fake.advance(3)
    w.clock.advance(seconds=30); b.tick(); b.drain()
    assert len(applied_rows(w)) == 2

def test_main_without_token_exits_zero_and_records_fault(work_cfg_env, monkeypatch):
    cfg, sb_home = work_cfg_env                               # SB_CONFIG·SB_HOME을 tmp로 둔 fixture
    monkeypatch.setattr("sb.messenger.works.read_token", fake_no_token)   # WorksError(kind="no-token")를 냄
    assert bot.main(["run"]) == 0 and read_fault(cfg, sb_home)["kind"] == "no-token"

# test_install.py
def test_bot_agent_installed_for_works(...):
    ...  # 기존 slack 봇 설치 테스트를 messenger={"type": "works", ...}로 한 번 더 돌려 bot plist가 생기는지 본다
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_works_bot.py tests/test_install.py -q`. Expected: 새 테스트 FAIL
- [ ] **Step 3:** 구현한다. `Bot.__init__`이 Slack에만 쓰는 부분(app_token, connect)은 기본값이 있으므로, `WorksBot`은 `super().__init__(cfg, messenger, "", …)`로 부른다. 테스트의 봇 시계와 `FakeWorks` 시계는 같은 값을 쓴다(초 단위 `advance(seconds=)`가 있는 시계를 test_works_bot 안에 둔다).
- [ ] **Step 4:** `.venv/bin/python -m pytest -q`. Expected: 전부 PASS
- [ ] **Step 5:** `git commit -am "feat: Works 상주 봇 — 30초 폴링, 5분 probe, 설치기가 works에도 봇을 올림"`

---

### Task 10: 고장 알림, doctor, `sb works` 명령, 문서

**Files:**
- Create: `src/sb/works_cli.py`, `docs/notes/works-setup.md`
- Modify: `src/sb/session_start.py:201-291`(`build_context`), `src/sb/bot.py`(`main`의 doctor가 works면 `works_cli.doctor`), `src/sb/cli.py`(`works` 명령, USAGE)
- Test: `tests/test_works_cli.py`, `tests/test_session_start.py`(새 테스트만 더한다)

**Interfaces:**
- Consumes: Task 2 `fault_warning`, `read_fault`, Task 3, Task 9
- Produces:
  - `build_context`는 cfg가 있고 `fault_warning(cfg, sb_home)`이 값을 주면 warns에 더한다. 파일만 읽고 네트워크는 쓰지 않는다.
  - `works_cli.doctor(cfg, *, token_reader=None, api_factory=None, is_loaded=None, sb_home=None, now=_now) -> List[str]`. 한 줄씩 `OK …`/`FAIL …`이다.
    - 설정 다섯 칸
    - 토큰이 있는지(길이만 보고, 400자 미만이면 "잘렸을 수 있음")
    - 참여자 목록 읽기
    - user·sender가 멤버인지
    - 봇 LaunchAgent
    - 접근 창(지금 Slack doctor와 같은 줄)
    - 고장 기록(있으면 FAIL과 `read -rs T && security add-generic-password -U -a second-brain -s dev.second-brain.<purpose>.works-msg -w "$T"; unset T` 안내)
    - 보내는 호출은 하지 않는다.
  - `works_cli.main(args) -> int`
    - `members`: `userId  userName`을 줄마다 stdout에 쓴다. 로그는 남기지 않는다.
    - `send-test --yes`: `second-brain 시험 글 (<기기>, <시각>)` 한 건을 멘션해서 보낸다. `--yes`가 없으면 보내지 않고 2를 돌려준다.
  - `cli.py`: `sb works members|send-test`

- [ ] **Step 1: 실패하는 테스트**

```python
def test_session_start_warns_on_fault(cfg_work, sb_home):
    record_fault(cfg_work, WorksError("list", "auth", 401, "no"), NOW, sb_home)
    _, warns = build_context(cfg_work, None, False, sb_home=sb_home)
    assert any("Works 메신저가 끊겼습니다" in w for w in warns)
    clear_fault(cfg_work, sb_home)
    _, warns = build_context(cfg_work, None, False, sb_home=sb_home)
    assert not any("Works" in w for w in warns)

def test_doctor_ok_and_sends_nothing(works_doctor_world):
    lines = works_cli.doctor(**works_doctor_world.kw)
    assert all(l.startswith("OK") for l in lines)
    assert not [c for c in works_doctor_world.fake.calls if c[0] != "members"]

def test_doctor_short_token_and_missing_member(works_doctor_world):
    w = works_doctor_world.with_token("x" * 128).without_member("USB")
    bad = [l for l in works_cli.doctor(**w.kw) if l.startswith("FAIL")]
    assert any("잘렸을 수 있음" in l for l in bad) and any("멤버" in l for l in bad)

def test_send_test_needs_yes(works_cli_world, capsys):
    assert works_cli.main(["send-test"]) == 2 and works_cli_world.fake.sent() == []
    assert works_cli.main(["send-test", "--yes"]) == 0 and len(works_cli_world.fake.sent()) == 1

def test_members_prints_ids_without_logging(works_cli_world, capsys):
    assert works_cli.main(["members"]) == 0
    out = capsys.readouterr().out
    assert "UME" in out and not any(works_cli_world.log_dir.glob("*"))
```

- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_works_cli.py tests/test_session_start.py -q`. Expected: 새 테스트 FAIL
- [ ] **Step 3:** 구현한다.
- [ ] **Step 4:** `docs/notes/works-setup.md`를 쓴다. `slack-setup.md`의 모양으로, 설계 7절의 순서를 따른다. 회사 주소와 ID는 `<API 주소>` 같은 자리표시로 둔다. 4절의 Keychain 명령과 "128자 잘림" 주의도 넣는다.
- [ ] **Step 5:** `.venv/bin/python -m pytest -q`. Expected: 전부 PASS
- [ ] **Step 6:** `grep -rnE "navercorp|worksmobile|[0-9a-f]{8}-[0-9a-f]{4}-" src tests docs` 결과가 비어 있는지 확인한다(사내 주소·ID가 없음).
- [ ] **Step 7:** `git add -A src tests docs && git commit -m "feat: Works 고장 알림(세션 시작·doctor), sb works members·send-test, 설치 안내"`

---

## 실제 연결 확인 (코드 다음, 사용자 준비 뒤)

설계 7절을 따른다. 이 계획의 구현은 여기서 끝나고, 아래는 사용자와 같이 한다.

1. 사용자가 PAT를 발급하고, 채널에 초대하고, 두 Mac의 Keychain에 토큰을 넣는다. 토큰 값은 채팅에 내지 않는다.
2. `sb works members`로 ID를 확인하고 `config.json`의 `messenger`를 채운다.
3. `scripts/install-app.sh`를 다시 실행하고 `sb bot doctor`를 돌린다.
4. **사용자 승인 뒤** `sb works send-test --yes`를 실행한다. 실제 보고 스레드에 답해 반영과 휴대폰 알림을 확인한다.
