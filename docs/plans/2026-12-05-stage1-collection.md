# Second Brain 1단계(수집) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 각 기기에서 세션 중에 수집함(`inbox/<session_id>.jsonl`)이 쌓이고, 장기기억(`important/index.md`)과 작업 일지 "현재 상태"가 세션마다 들어가고, `second-brain` 스킬로 노트를 찾을 수 있게 한다.

**Architecture:** 저장소 하나에 Python 패키지 `sb`(표준 라이브러리만)를 두고, 진입점 `bin/sb`와 `bin/sb-note`가 hook·메모·검색 범위·설치를 모두 처리한다. 설치본은 개발 폴더와 따로 `~/.second-brain/app`(GitHub 저장소의 clone, `origin/main`을 detached checkout)이고, Claude Code hook과 명령은 `~/.local/bin/sb`(설치본으로 가는 심볼릭 링크)를 부른다. 결과는 `~/.second-brain/config.json`이 가리키는 brain 저장소 하나에 파일로만 남는다. 추출·승급·Slack(2–4단계)은 이 계획에 없다.

**Tech Stack:** Python 3.9 표준 라이브러리(`/usr/bin/python3`, macOS 기본), 테스트는 pytest(`uv run pytest`, 개발용만), Claude Code hooks·skills.

**Spec:** iCloud `Second Brain 설계/Second Brain 설계.md` (최종 규칙), `Second Brain 의사결정.md` (D1–D80). 규칙 끝의 (D번호)는 의사결정 문서의 결정이다. 실행하는 사람은 계획과 함께 설계 문서의 "계정·기기·저장소", "기록 수집 (각 기기)", "계층별 사용 방식과 검색", "루틴과 Slack > 공통 규칙"을 읽는다.

**Hook 조사 근거:** Claude Code 공식 hooks 문서(`https://code.claude.com/docs/en/hooks.md`, 2026-12-05 확인, 이 기기 Claude Code 2.1.337)와 env-vars 문서.
- `Stop` 입력에는 공통 필드(`session_id`, `transcript_path`, `cwd`, `permission_mode`, `hook_event_name`)와 `stop_hook_active`, `last_assistant_message`, `background_tasks`, `session_crons`가 있다. `last_assistant_message`는 "Claude의 마지막 응답의 텍스트 내용"이다.
- 문서는 "transcript 파일은 비동기로 쓰여 hook이 실행될 때 이번 턴의 마지막 메시지가 아직 없을 수 있다. 이번 턴의 최종 답변 글이 필요하면 transcript 대신 `last_assistant_message`를 쓰라"고 적는다. 그래서 transcript 파싱은 대안으로만 둔다.
- 대화 기록(transcript)은 JSONL이다. 이 기기에서 본 형식: 한 줄에 객체 하나, `type`이 `user`/`assistant`/기타 메타(`attachment`, `mode` 등). `assistant` 줄은 `message.content`에 블록 하나(`text` 또는 `tool_use`)씩 나뉘어 쓰이고, 도구 결과는 `type: user` 줄의 `tool_result` 블록이다.
- `SessionStart`의 `source`는 `startup`, `resume`, `clear`, `compact`, `fork`다. `additionalContext`·`systemMessage`는 각각 **10,000자**가 상한이고, 넘으면 파일로 빠지고 앞 2,000자만 보인다.
- `CLAUDE_CODE_SESSION_ID`는 Bash 도구와 hook 하위 프로세스에 들어가고 hook 입력의 `session_id`와 같다(`/clear` 때 갱신).
- `AskUserQuestion`의 `tool_input.questions[]`는 `question`, `header`, `options[{label, description}]`, `multiSelect`이고, 답은 `answers`(질문 글 → 고른 label, 여러 개는 쉼표로 이음) 객체다. `PostToolUse`의 `tool_response` 모양은 도구마다 다르므로 Task 1에서 실제 값을 본다.
- `--settings '<json 또는 파일>'`로 한 번의 실행에만 설정을 더할 수 있다. Task 1은 이것으로 `~/.claude/settings.json`을 건드리지 않고 확인한다.

## Global Constraints

- 실행 코드는 Python 3.9 표준 라이브러리만 쓴다. 3.10 이상 문법(`match`, 런타임 `X | Y` 타입)을 쓰지 않고, 모듈마다 `from __future__ import annotations`를 둔다. 외부 패키지는 테스트용 pytest 하나다.
- hook은 어떤 경우에도 exit 0으로 끝나고 세션을 막지 않는다. 예외는 `~/.second-brain/logs/hook-errors.log`에 `<ts> <event> <예외 클래스>: <메시지>` 한 줄로 남긴다.
- stdout에는 `session-start`만 JSON 객체 하나를 쓴다. 나머지 hook은 stdout에 아무것도 쓰지 않는다.
- 수집 끄기: 환경 변수 `SB_DISABLE_HOOKS=1`이거나 hook 입력의 `cwd`가 `~/.second-brain/` 아래(루틴 실행 폴더 `~/.second-brain/run` 포함)이면 수집·사용 기록 hook과 `sb-note`는 아무것도 쓰지 않는다. 2단계 이후 루틴·봇은 `~/.second-brain/run`에서 `SB_DISABLE_HOOKS=1`로 `claude -p`를 띄운다 (D25, D33).
- 다른 hook이 떼어 낸 `claude -p` 세션(예: 사용자의 log-conversation hook, Stop·SessionEnd·PreCompact 때 실행)은 `CLAUDE_HOOK_SPAWNED=1`을 갖는다. 이것도 끄기로 본다(수집·사용 기록·`sb-note` 모두). Task 11 실제 설치에서 자동 세션 파일이 수집함에 생겨 더했다 (2026-12-05).
- 용도마다 저장소는 하나다. 설정의 `brain_root`만 쓰고, 그 경로가 지금 없으면(예: 회사용 기기에서 WORKS가 없음) 수집과 사용 기록을 건너뛴다. 다른 곳에 대신 쓰지 않는다 (D35, D61).
- 수집함 본문 정리(D68): 자유 텍스트 필드에만 한다. 펜스 코드 블록(```` ``` ````·`~~~`)은 `[코드 n줄 생략]`(n은 여는·닫는 줄을 뺀 본문 줄 수)으로 바꾸고, 알려진 형식의 비밀값만 가리고(`[REDACTED]`), 길이는 자르지 않는다. 구조 값(`ts`, `session_id`, `device`, `cwd`, `kind`, `transcript_path`)은 그대로 둔다.
- 수집함에는 도구 호출·도구 결과·파일 내용을 적지 않는다. 예외는 `AskUserQuestion`의 질문·선택지·답이다.
- usage 파일은 `usage/<purpose>-<device>.jsonl` 하나에 덧붙이고 `ts`, `id`, `event`만 적는다 (D11, D61).
- JSONL 한 줄은 `os.open(O_WRONLY|O_APPEND|O_CREAT)` 뒤 `os.write` 한 번으로 쓴다(`ensure_ascii=False`, 끝에 `\n`). 여러 세션이 같은 usage 파일에 동시에 써도 줄이 섞이지 않게 하려는 것이다.
- `session_id`는 `^[A-Za-z0-9-]+$`만 파일 이름에 쓴다. 아니면 쓰지 않고 오류 로그를 남긴다.
- 2단계 이후 구조(D79, D80): 파일을 바꾸는 코드는 `sb.fsio`의 함수만 쓴다. 2단계의 LLM 단계는 JSON 판단만 돌려주고, 스크립트가 이 함수들로 파일을 바꾼다. 이 계획에서는 LLM 코드를 만들지 않는다.
- 루틴이 만드는 인덱스(`important/index.md`, `base/index.md`)는 손으로 고치지 않는다 (D22). 1단계는 없을 때 빈 시드만 만든다.

## Review Focus

1. **클라우드 파일이 로컬에 없음**: WORKS가 마운트되지 않았거나 iCloud 파일을 아직 내려받지 않음 → 세션은 평소대로 시작하고 `systemMessage` 경고 한 줄만 나온다. 다른 저장소에 쓰지 않는다. Task 2·4·8의 테스트가 고정한다.
2. **hook 입력이 깨졌거나 코드가 예외를 던짐** → exit 0, stdout 비어 있음(session-start는 안내만 든 JSON), 오류 로그 한 줄. Task 4가 고정한다.
3. **프롬프트·답변·질문 답에 비밀값을 붙여 넣음** → 수집함에는 가려진 값만 남는다. Task 3·4·5가 고정한다.
4. **장기기억 인덱스가 10,000자를 넘음** (200줄이어도 한글이면 넘을 수 있다) → 안내는 항상 들어가고, 인덱스·현재 상태는 상한 안으로 줄여 넣고 경고한다. 넘긴 채 내보내면 Claude는 앞 2,000자 미리보기만 본다. Task 8이 고정한다.
5. **다시 설치하거나 기존 hook이 있는 settings.json** → 기존 hook은 그대로고 sb hook은 한 벌만 있다. 설정 파일이 이미 있으면 덮지 않는다. Task 10이 고정한다.

---

## File Structure

```
second-brain/
├── pyproject.toml                 # pytest 설정 (pythonpath=src, testpaths=tests), dev 의존성 pytest
├── .python-version                # 3.9
├── .gitignore                     # __pycache__/ .venv/ .pytest_cache/ .DS_Store
├── bin/sb                         # #!/usr/bin/python3 진입점: 링크를 풀어 src를 sys.path에 넣고 sb.cli.main
├── bin/sb-note                    # 같은 방식으로 sb.cli.main(["note", *argv])
├── src/sb/__init__.py
├── src/sb/config.py               # 설정 읽기, brain 경로 계산
├── src/sb/fsio.py                 # JSONL 덧붙이기, 원자적 쓰기 (모든 파일 쓰기의 통로)
├── src/sb/textclean.py            # 코드 블록 생략, 비밀값 가림
├── src/sb/inbox.py                # 수집함 항목 만들기·쓰기
├── src/sb/hooks.py                # hook 입력 해석, 끄기 판정, 이벤트별 처리, 오류 격리
├── src/sb/note.py                 # sb-note
├── src/sb/usage.py                # read 사용 기록
├── src/sb/project.py              # 작업 폴더 → 프로젝트 이름 (2단계 추출도 같은 함수를 쓴다)
├── src/sb/session_start.py        # SessionStart 컨텍스트
├── src/sb/install.py              # settings.json 병합, brain 뼈대, 링크, 설정 파일
├── src/sb/cli.py                  # 하위 명령: hook, note, roots, install
├── skill/second-brain/SKILL.md    # 검색 스킬
├── scripts/install-app.sh         # ~/.second-brain/app clone·갱신 후 sb install 호출
├── tools/hook-probe/probe.py      # Task 1 확인용: hook 입력을 파일로 떠 둔다
├── docs/notes/hook-inputs.md      # Task 1 결과
└── tests/
    ├── fixtures/hooks/*.json      # Task 1에서 뜬 실제 hook 입력(가명 처리)
    └── test_*.py                  # 모듈마다 하나
```

---

### Task 1: Stop hook과 hook 입력 실제 확인

코드는 확인용 probe만 만든다. 사용자의 `~/.claude/settings.json`은 건드리지 않고 `--settings`로 이번 실행에만 probe hook을 더한다. 대화형 확인(Step 4)은 사용자가 직접 답해야 하므로 시작 전에 사용자에게 알린다.

**Files:**
- Create: `tools/hook-probe/probe.py`, `tools/hook-probe/settings.template.json`, `docs/notes/hook-inputs.md`, `tests/fixtures/hooks/{user_prompt_submit,post_tool_use_ask,post_tool_use_read,stop,session_start_startup}.json`

**Interfaces:**
- Produces: `tests/fixtures/hooks/*.json` (Task 4·5·7·8의 테스트가 읽는다). `docs/notes/hook-inputs.md`에 아래 판정 결과(A/B/C)를 적는다. Task 5의 Stop 처리 방식이 이 판정을 따른다.

- [ ] **Step 1: probe 작성.** `probe.py <event>`는 stdin 전체를 읽어 `{"event", "stdin": <파싱한 JSON>, "env_session_id": os.environ.get("CLAUDE_CODE_SESSION_ID")}`를 `$SB_PROBE_DIR/<event>-<ns 시각>.json`에 쓰고 아무것도 출력하지 않고 exit 0. `settings.template.json`은 `UserPromptSubmit`, `PostToolUse`(matcher `AskUserQuestion|Read|Bash`), `Stop`, `SessionStart`(matcher 없음)에 `python3 <probe 절대 경로> <event>`를 건다.

- [ ] **Step 2: 비대화형 확인.**

```bash
export SB_PROBE_DIR="$(mktemp -d)"; W="$(mktemp -d)"; cd "$W"
sed "s#@PROBE@#$OLDPWD/tools/hook-probe/probe.py#g" "$OLDPWD/tools/hook-probe/settings.template.json" > settings.json
claude -p --settings ./settings.json '먼저 "확인 시작"이라고 한 줄 쓴 뒤 Bash로 echo $CLAUDE_CODE_SESSION_ID 를 실행하고, 그다음 이 폴더의 settings.json을 Read로 읽은 뒤, 마지막에 코드 블록 하나(```python\nprint(1)\n```)가 든 두 문단짜리 답을 써.'
ls "$SB_PROBE_DIR"
```
Expected: `UserPromptSubmit`, `PostToolUse`(Bash, Read), `Stop`, `SessionStart` 파일이 생긴다.

- [ ] **Step 3: Stop 입력 판정.** `stop-*.json`에서 다음을 확인해 `docs/notes/hook-inputs.md`에 적는다.
  - `last_assistant_message`가 있고 비어 있지 않은가.
  - 마지막 두 문단과 코드 블록이 그대로 들어 있는가.
  - 도구 호출 전 글("확인 시작")도 들어 있는가, 아니면 마지막 응답 글만인가.
  - `env_session_id == stdin.session_id`인가 (sb-note 근거, D63).
  - 같은 시점의 `transcript_path` 파일 끝에 마지막 답변 글이 이미 있었는가 (`stop-*.json`의 시각과 transcript 마지막 `assistant` `text` 블록을 비교).

- [ ] **Step 4: 대화형 확인 (사용자 참여).** 같은 임시 폴더에서 `claude --settings ./settings.json`을 열고 사용자에게 다음을 부탁한다: (1) "AskUserQuestion으로 선택지 두 개짜리 질문을 하나 해 줘"라고 입력하고 답한다, (2) 한 질문은 여러 개 고르기로 한 번 더, (3) `/compact`, (4) `/clear`, (5) 종료 후 `claude --resume`으로 같은 세션을 연다. 확인할 것: `post_tool_use`의 `tool_response`에서 답이 어디에 어떤 모양으로 있는지, `SessionStart.source`가 `compact`·`clear`·`resume`으로 오는지, `/clear` 뒤 `session_id`가 바뀌는지.

- [ ] **Step 5: fixture 저장.** 각 이벤트 하나씩을 `tests/fixtures/hooks/`에 저장한다. `session_id`는 `11111111-2222-3333-4444-555555555555`, 경로는 `/Users/tester/...`, 사용자 글은 짧은 한국어 예문으로 바꾼다. 필드 이름·구조는 바꾸지 않는다.

- [ ] **Step 6: 판정을 적는다.** `docs/notes/hook-inputs.md`에 아래 중 하나를 적는다.
  - **A (예상)**: `last_assistant_message`가 늘 있다 → Task 5는 이 필드만 쓴다. 마지막 응답 글만 담기고 도구 호출 사이의 글이 빠지면 그 사실을 적는다. 결정과 이유는 대개 마지막 답에 있으므로 받아들인다 (D68의 "그 턴의 Claude 답변 글").
  - **B**: 필드가 없거나 빈 경우가 있다 → Task 5의 대안 경로를 함께 구현한다: `transcript_path`를 끝에서부터 읽어, 마지막 "실제 사용자 프롬프트"(`type == "user"`이고 `message.content`가 문자열이거나 `tool_result`가 아닌 `text` 블록만 있는 줄) 뒤의 `assistant` `text` 블록을 순서대로 이어 붙인다. 이번 턴 글이 하나도 없으면 0.3초 간격으로 3번까지 다시 읽는다. 이렇게 얻은 항목에는 `"source": "transcript"`를 붙인다.
  - **C**: 둘 다 믿을 수 없다 → 이 계획을 멈추고 사용자에게 묻는다. 제안할 대안은 "다음 `UserPromptSubmit`(그리고 다음 `SessionStart`) 때 transcript에서 앞 턴의 답변 글을 읽어 적는다"이다. 그때는 transcript가 다 쓰여 있다. 단 세션의 마지막 턴은 다음 입력이 없으면 늦게 적히거나 빠진다.

- [ ] **Step 7: Commit**

```bash
git add tools/hook-probe docs/notes/hook-inputs.md tests/fixtures/hooks
git commit -m "chore: hook 입력 실제 확인과 fixture"
```

---

### Task 2: 저장소 뼈대와 설정

**Files:**
- Create: `pyproject.toml`, `.python-version`, `.gitignore`, `bin/sb`, `src/sb/__init__.py`, `src/sb/config.py`, `src/sb/fsio.py`, `src/sb/cli.py`
- Test: `tests/test_config.py`, `tests/test_fsio.py`

**설정 파일 형식** (`~/.second-brain/config.json`, D37·D58·D75·D78):

```json
{
  "version": 1,
  "purpose": "personal",
  "device": "macbook-air",
  "brain_root": "~/Library/Mobile Documents/com~apple~CloudDocs/second-brain",
  "messenger": null
}
```
- `purpose`: `personal` 또는 `work`. `device`: `^[a-z0-9-]+$`. `brain_root`: `~`를 펼친다. 상대 brain의 경로는 넣지 않는다(D58).
- `messenger`: `null` 또는 객체. 1단계는 모양만 검사한다(객체이면 `type` 문자열 필수). 4단계가 `{"type": "slack", ...}`로 채운다.
- 모르는 키는 무시한다(뒤 단계가 키를 더할 수 있게).

**Interfaces:**
- Produces:
  - `class ConfigError(Exception)`
  - `@dataclass(frozen=True) class Config: purpose: str; device: str; brain_root: Path; messenger: Optional[dict]`
  - `SB_HOME = Path.home() / ".second-brain"`, `DEFAULT_CONFIG_PATH = SB_HOME / "config.json"`, `LOG_DIR = SB_HOME / "logs"`
  - `load_config(path: Path = DEFAULT_CONFIG_PATH) -> Config`: 파일 없음·JSON 오류·값 오류는 모두 `ConfigError`
  - `brain_available(cfg) -> bool`: `brain_root.is_dir()`
  - `inbox_file(cfg, session_id: str) -> Path`: `brain_root/"inbox"/f"{session_id}.jsonl"` (형식이 틀린 id는 `ValueError`)
  - `usage_file(cfg) -> Path`: `brain_root/"usage"/f"{purpose}-{device}.jsonl"`
  - `search_roots(cfg) -> list[Path]`: `base`, `important`, `projects` 중 있는 것 (D24, D34)
  - `fsio.append_jsonl(path: Path, obj: dict) -> None`: 상위 폴더가 없으면 만든다. Global Constraints의 한 번 쓰기 규칙.
  - `fsio.atomic_write_text(path: Path, text: str) -> None`: 같은 폴더 임시 파일 → `os.replace`
  - `cli.main(argv: list[str]) -> int`: 이 Task에서는 하위 명령 틀만 둔다(모르는 명령은 stderr 사용법, 2).

- [ ] **Step 1: 실패하는 테스트 작성**

```python
# tests/test_config.py — 모두 tmp_path
def test_load_valid(tmp_path):
    p = write_cfg(tmp_path, purpose="work", device="macbook-pro", brain_root=str(tmp_path / "b"))
    cfg = load_config(p)
    assert (cfg.purpose, cfg.device, cfg.brain_root, cfg.messenger) == ("work", "macbook-pro", tmp_path / "b", None)
def test_tilde_expanded(tmp_path):        # "~/x" → Path.home() / "x"
def test_rejects_unknown_purpose(tmp_path):   # "company" → ConfigError
def test_rejects_bad_device(tmp_path):        # "Mac Mini" → ConfigError
def test_missing_file_is_config_error(tmp_path)
def test_broken_json_is_config_error(tmp_path)
def test_messenger_object_needs_type(tmp_path) # {"channel": "x"} → ConfigError
def test_unknown_keys_ignored(tmp_path)
def test_paths(tmp_path):
    cfg = Config("personal", "macmini", tmp_path, None)
    assert usage_file(cfg) == tmp_path / "usage" / "personal-macmini.jsonl"
    assert inbox_file(cfg, "abc-1") == tmp_path / "inbox" / "abc-1.jsonl"
def test_inbox_file_rejects_bad_id(tmp_path):   # "../x" → ValueError
def test_brain_unavailable_when_missing(tmp_path)   # brain_root 없음 → False
def test_search_roots_only_existing(tmp_path)       # base/만 있으면 [tmp_path/"base"]

# tests/test_fsio.py
def test_append_creates_parent_and_lines(tmp_path)  # 두 번 → 두 줄, 각 줄 json.loads 성공, 한글 그대로
def test_atomic_write_replaces(tmp_path)
```

- [ ] **Step 2: 실패 확인** — Run: `uv run pytest tests/test_config.py tests/test_fsio.py -q` / Expected: `ModuleNotFoundError: No module named 'sb'`
- [ ] **Step 3: 구현.** `pyproject.toml`: `[project] requires-python = ">=3.9"`, `[dependency-groups] dev = ["pytest"]`, `[tool.pytest.ini_options] pythonpath = ["src"]`, `testpaths = ["tests"]`. `bin/sb`는 `#!/usr/bin/python3`, `Path(__file__).resolve().parent.parent / "src"`를 `sys.path` 맨 앞에 넣고 `sys.exit(main(sys.argv[1:]))`. 실행 권한을 준다.
- [ ] **Step 4: 통과 확인** — 같은 명령 / Expected: all passed
- [ ] **Step 5: Commit** — `git add -A && git commit -m "feat: 저장소 뼈대와 기기 설정"`

---

### Task 3: 본문 정리 (코드 블록 생략, 비밀값 가림)

**Files:**
- Create: `src/sb/textclean.py`
- Test: `tests/test_textclean.py`

**Interfaces:**
- Produces:
  - `REDACTED = "[REDACTED]"`
  - `strip_code_blocks(text: str) -> str`: 줄 맨 앞(앞 공백 3칸까지)의 ```` ``` ```` 또는 `~~~` 3개 이상으로 열고, 같은 문자로 같은 길이 이상인 줄로 닫는 블록을 `[코드 n줄 생략]` 한 줄로 바꾼다. 닫히지 않은 블록은 글 끝까지를 블록으로 본다. 인라인 `` `code` ``는 그대로 둔다. 같은 줄 안에서 백틱이 다시 나오는 줄(예: ```` ```ls``` ````)은 펜스가 아니라 인라인 코드로 본다(CommonMark: 백틱 펜스의 info 문자열에는 백틱이 없다). 4칸 이상 들여쓴 펜스는 CommonMark상 펜스가 아니므로 그대로 둔다.
  - `redact(text: str) -> str`: 아래 패턴만 가린다.
  - `clean_text(text: str) -> str`: `redact(strip_code_blocks(text))`
  - `clean_obj(obj)`: dict·list 안의 문자열에 `clean_text`를 재귀 적용 (키는 그대로)

`redact` 패턴(이 값 그대로):
- `-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----` (DOTALL) → 통째로 `[REDACTED]`
- `gh[opsu]_[A-Za-z0-9]{20,}`, `github_pat_[A-Za-z0-9_]{20,}`, `xox[abprs]-[A-Za-z0-9-]{10,}`, `xapp-[A-Za-z0-9-]{10,}`, `AKIA[0-9A-Z]{16}`, `sk-[A-Za-z0-9_-]{20,}`, `sk-ant-[A-Za-z0-9_-]{20,}`, `AIza[0-9A-Za-z_-]{35}`, `eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}`(JWT), `Bearer\s+[A-Za-z0-9._~+/=-]{20,}`
- `(?i)(?<![A-Za-z0-9])(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)([\"']?\s*[:=]\s*)(?:\"[^\"\n]*\"|'[^'\n]*'|\S+)` → 키와 구분자는 두고 값만 가린다.
  - 키 앞은 `\b`가 아니라 "영숫자가 아님"으로 본다. 그래서 `DB_PASSWORD=`, `AWS_SECRET_ACCESS_KEY=`, `access_token=`, `client_secret:`처럼 `_` 뒤에 오는 키도 잡는다.
  - 키 뒤의 따옴표와 따옴표로 감싼 값도 받는다. 그래서 JSON의 `"password": "값"`도 값 전체를 가린다.
  - (2026-12-05 코드 리뷰로 바꿈. 처음 규칙은 `\b(...)(\s*[:=]\s*)\S+`였다.)

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_code_block_replaced():
    t = "앞\n```python\na = 1\nb = 2\n```\n뒤"
    assert strip_code_blocks(t) == "앞\n[코드 2줄 생략]\n뒤"
def test_tilde_fence_and_longer_fence():      # "~~~\nx\n~~~" → "[코드 1줄 생략]"; "````\n```\nx\n````" → "[코드 2줄 생략]"
def test_unclosed_fence_to_end():             # "앞\n```\nx\ny" → "앞\n[코드 2줄 생략]"
def test_inline_code_kept():                  # "`sb-note` 실행" 그대로
def test_empty_block():                       # "```\n```" → "[코드 0줄 생략]"
@pytest.mark.parametrize("secret", ["ghp_" + "a"*36, "github_pat_" + "A1_"*10, "xoxb-1234567890-abcdef",
    "xapp-1-A0-123-abcdef", "AKIA" + "A"*16, "sk-ant-" + "x"*30, "AIza" + "a"*35,
    "eyJhbGciOiJI.eyJzdWIiOiIx.SflKxwRJSMeKK", "Bearer " + "t"*30])
def test_tokens_redacted(secret):
    assert secret not in redact(f"값은 {secret} 입니다")
def test_key_value_keeps_key():               # "password=hunter2 그리고" → "password=[REDACTED] 그리고"
def test_private_key_block():                 # BEGIN…END 블록 → "[REDACTED]"
def test_plain_korean_unchanged():            # "D68 본문 정리를 확인하자" 그대로
def test_clean_obj_nested():                  # {"a": ["token: abc123"], "k": 1} → {"a": ["token: [REDACTED]"], "k": 1}
```

- [ ] **Step 2: 실패 확인** — Run: `uv run pytest tests/test_textclean.py -q` / Expected: import 실패
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 같은 명령 / Expected: all passed
- [ ] **Step 5: Commit** — `git commit -m "feat: 수집함 본문 정리"`

---

### Task 4: hook 실행기와 사용자 메시지 수집

**Files:**
- Create: `src/sb/inbox.py`, `src/sb/hooks.py`
- Modify: `src/sb/cli.py` (`hook <event>` 하위 명령)
- Test: `tests/test_inbox.py`, `tests/test_hooks.py`

**수집함 항목 형식** (모든 kind 공통 + kind별 필드):

```json
{"v": 1, "ts": "2026-12-05T10:00:00+09:00", "session_id": "...", "device": "macbook-air",
 "cwd": "/Users/...", "kind": "user", "transcript_path": "/Users/.../x.jsonl", "text": "..."}
```
- `kind`: `user`(사용자 메시지), `agent`(다른 에이전트가 `hc send`로 보낸 메시지), `qa`(질문 답변), `assistant`(Claude 답변), `note`(sb-note 메모)
- `ts`는 로컬 시간대 ISO8601 초 단위. `transcript_path`는 hook 입력에 있을 때만 넣는다 (설계 "함께 적는 것").

**Interfaces:**
- Consumes: Task 2 `Config`, `load_config`, `brain_available`, `inbox_file`, `LOG_DIR`, `fsio.append_jsonl`. Task 3 `clean_text`
- Produces:
  - `inbox.make_entry(cfg: Config, kind: str, session_id: str, cwd: str, now: datetime, transcript_path: Optional[str] = None, **fields) -> dict`
  - `inbox.append_entry(cfg: Config, entry: dict) -> Optional[Path]`: `brain_available`가 거짓이면 쓰지 않고 None. 아니면 `inbox_file`에 덧붙이고 경로를 돌려준다.
  - `hooks.collection_disabled(env: Mapping[str, str], cwd: str, sb_home: Path = SB_HOME) -> bool`: Global Constraints의 끄기 규칙
  - `hooks.run_hook(event: str, stdin_text: str, env: Mapping[str, str], now: datetime, config_path: Path, log_dir: Path) -> str`: 돌려준 문자열이 stdout이다. `event`는 `user-prompt`, `post-tool-use`, `stop`, `session-start`. 이 Task는 `user-prompt`만 처리하고 나머지는 `""`(Task 5·7·8이 채운다).
  - `user-prompt`: `kind "user"`, `text = clean_text(payload["prompt"])`. 빈 프롬프트는 적지 않는다.
    - 프롬프트가 `<hc from=`으로 시작하면(앞 공백 허용) `kind "agent"`로 적고, 보낸 주소가 있으면 `"from"`(예: `"t10"`)을 더한다. 본문 정리는 같다. 사용자 글이 아니므로 2단계 추출이 사용자 결정으로 보지 않게 하려는 것이다 (2026-12-05 사용자 결정).
  - `cli.main(["hook", event])`: stdin을 읽고 `run_hook`을 부르고 결과를 그대로 쓰고 0. `config_path`는 env `SB_CONFIG`, 없으면 `DEFAULT_CONFIG_PATH`.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
# tests/test_hooks.py — fixture: brain 폴더를 만든 Config를 config.json으로 저장 (cfg_path, brain, log_dir)
NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone(timedelta(hours=9)))

def test_user_prompt_appends_inbox(cfg_path, brain, log_dir):
    payload = {**load_fixture("user_prompt_submit"), "prompt": "token=abcd1234 확인\n```\nx\n```"}
    assert run_hook("user-prompt", json.dumps(payload), {}, NOW, cfg_path, log_dir) == ""
    e = read_lines(brain / "inbox" / f"{payload['session_id']}.jsonl")[0]
    assert e["kind"] == "user" and e["v"] == 1 and e["device"] == "macbook-air"
    assert e["text"] == "token=[REDACTED] 확인\n[코드 1줄 생략]"
    assert e["ts"] == "2026-12-05T10:00:00+09:00" and e["cwd"] == payload["cwd"]
    assert e["transcript_path"] == payload["transcript_path"]
def test_two_prompts_two_lines(...)
def test_disabled_by_env(...)                 # {"SB_DISABLE_HOOKS": "1"} → inbox 없음
def test_disabled_in_run_dir(...)             # cwd = <sb_home>/run → inbox 없음
def test_brain_missing_writes_nothing(...)    # brain 폴더 삭제 → 어디에도 파일 없음, 오류 로그 없음
def test_bad_json_is_swallowed(...)           # stdin "{" → "", hook-errors.log 1줄
def test_missing_config_is_silent(...)        # 없는 config_path → "", 예외 없음, 로그 없음
def test_bad_session_id_not_written(...)      # "../x" → 파일 없음, 오류 로그 1줄
def test_unknown_event_returns_empty(...)
```
(`dict | dict`는 3.9에서 안 되므로 테스트에서도 `{**a, **b}`로 쓴다.)

- [ ] **Step 2: 실패 확인** — Run: `uv run pytest tests/test_hooks.py tests/test_inbox.py -q` / Expected: import 실패
- [ ] **Step 3: 구현.** `run_hook`은 본문 전체를 `try/except Exception`으로 감싼다. `ConfigError`는 로그 없이 `""`.
- [ ] **Step 4: 통과 확인** — 같은 명령 / Expected: all passed
- [ ] **Step 5: 진입점 확인** — Run: `echo '{}' | SB_CONFIG=/nonexistent ./bin/sb hook user-prompt; echo "exit=$?"` / Expected: 출력 없이 `exit=0`
- [ ] **Step 6: Commit** — `git commit -m "feat: hook 실행기와 사용자 메시지 수집"`

---

### Task 5: Claude 답변과 질문 답변 수집

**Files:**
- Modify: `src/sb/hooks.py` (`stop`, `post-tool-use`의 `AskUserQuestion` 분기)
- Test: `tests/test_hooks.py`

**Interfaces:**
- Consumes: Task 4 `make_entry`, `append_entry`, `run_hook`. Task 1 판정과 fixture
- Produces:
  - `stop`: `last_assistant_message`가 비어 있지 않은 문자열이면 `kind "assistant"`, `text = clean_text(...)`, `"source": "hook"`. 비어 있으면 적지 않는다. Task 1 판정이 **B**면 `hooks.read_turn_text(transcript_path: str, retries: int = 3, delay: float = 0.3) -> Optional[str]`(Task 1 Step 6 B의 규칙)를 더하고, 필드가 없을 때만 쓰며 `"source": "transcript"`를 붙인다.
  - `post-tool-use` + `tool_name == "AskUserQuestion"`: `kind "qa"`, `items`는 질문마다 `{"question", "header", "options": [label…], "multi": bool, "answer": str|None}`. 답은 Task 1에서 확인한 자리(예상: `tool_response.answers` 또는 `tool_input.answers`의 질문 글 키)에서 찾는다. 하나도 못 찾으면 `"raw_response": clean_obj(tool_response)`를 더한다. 질문·답 글에는 `clean_text`를 적용한다. `description`은 적지 않는다.
  - 그 밖의 도구는 이 Task에서 아무것도 하지 않는다(`Read`는 Task 7).

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_stop_records_last_message(...):
    p = {**load_fixture("stop"), "last_assistant_message": "결론은 A다.\n```py\nx=1\n```\nsk-ant-" + "k"*30}
    assert run_hook("stop", json.dumps(p), {}, NOW, cfg_path, log_dir) == ""
    e = last_line(...)
    assert e["kind"] == "assistant" and e["source"] == "hook"
    assert e["text"] == "결론은 A다.\n[코드 1줄 생략]\n[REDACTED]"
def test_stop_empty_message_skipped(...)      # "" 또는 필드 없음(판정 A) → 파일 없음
def test_stop_disabled_by_env(...)
def test_ask_user_question_recorded(...):     # post_tool_use_ask fixture → kind "qa", items[0]["answer"]가 fixture의 답과 같다
def test_ask_multi_select(...)                # 여러 개 고른 답 "A, B" → multi True, answer "A, B"
def test_ask_answer_missing_keeps_raw(...)    # 답 자리가 없는 tool_response → answer None, raw_response 있음
def test_other_tool_ignored(...)              # tool_name "Bash" → 파일 없음
# 판정 B일 때만:
def test_read_turn_text_from_transcript(tmp_path)  # 사용자 문자열 줄 → assistant text "a" → tool_use → user tool_result → assistant text "b" ⇒ "a\n\nb"
```

- [ ] **Step 2: 실패 확인** — Run: `uv run pytest tests/test_hooks.py -q` / Expected: 새 테스트 실패
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 같은 명령 / Expected: all passed
- [ ] **Step 5: Commit** — `git commit -m "feat: Claude 답변과 질문 답변 수집"`

---

### Task 6: sb-note 명령

**Files:**
- Create: `src/sb/note.py`, `bin/sb-note`
- Modify: `src/sb/cli.py` (`note` 하위 명령)
- Test: `tests/test_note.py`

**Interfaces:**
- Consumes: Task 2 `load_config`, `brain_available`. Task 4 `make_entry`, `append_entry`, `collection_disabled`. Task 3 `clean_text`
- Produces:
  - `NOTE_KINDS = ("decision", "rejection", "reversal", "scope", "mark", "end")`
  - `class UsageError(Exception)`, `@dataclass(frozen=True) class NoteCmd: kind: str; text: str; note_id: Optional[str]`
  - `parse_args(argv: list[str]) -> NoteCmd`: 형식 `sb-note <kind> "<한 줄>" [--note <노트 id>]`. UsageError: 모르는 kind, 빈 내용, 줄바꿈이 든 내용, `mark`인데 `--note` 없음, `mark`가 아닌데 `--note` 있음.
  - `run_note(argv: list[str], env: Mapping[str, str], cwd: str, now: datetime, config_path: Path) -> tuple[int, str, str]`: (종료 코드, stdout, stderr)
    - 성공: `(0, "sb-note: 기록됨\n", "")`. 항목은 `kind "note"`, `note_kind`, `text = clean_text(text)`, `mark`면 `note_id`. 세션은 `env["CLAUDE_CODE_SESSION_ID"]`.
    - UsageError: `(2, "", 사용법)`
    - 세션 id 없음·형식 오류: `(1, "", "sb-note: 세션 id(CLAUDE_CODE_SESSION_ID)가 없어 기록하지 않음\n")` (D63)
    - 설정 없음: `(1, "", "sb-note: 설정 파일이 없어 기록하지 않음\n")`
    - 수집 꺼짐: `(0, "sb-note: 건너뜀 (수집 꺼짐)\n", "")`
    - 저장소 없음: `(0, "sb-note: 건너뜀 (저장소 없음: <brain_root>)\n", "")`
    - 쓰기 실패(OSError): `(1, "", "sb-note: 기록 실패 (<예외>)\n")`
    - "기록됨"은 `append_jsonl`이 예외 없이 끝난 뒤에만 출력한다.
  - `bin/sb-note`: `bin/sb`와 같은 방식으로 `main(["note", *sys.argv[1:]])`

- [ ] **Step 1: 실패하는 테스트 작성**

```python
ENV = {"CLAUDE_CODE_SESSION_ID": "11111111-2222-3333-4444-555555555555"}
def test_decision_written(cfg_path, brain):
    code, out, err = run_note(["decision", "A안으로 감, 되돌리기 쉬워서"], ENV, "/w", NOW, cfg_path)
    assert (code, out) == (0, "sb-note: 기록됨\n")
    e = last_line(brain / "inbox" / (ENV["CLAUDE_CODE_SESSION_ID"] + ".jsonl"))
    assert (e["kind"], e["note_kind"], e["text"], e["cwd"]) == ("note", "decision", "A안으로 감, 되돌리기 쉬워서", "/w")
def test_mark_requires_note_id()              # parse_args(["mark", "중요"]) → UsageError
def test_mark_with_note_id(...)               # ["mark", "중요", "--note", "n-42"] → note_id "n-42"
def test_note_flag_only_for_mark()            # ["decision", "x", "--note", "n"] → UsageError
def test_end_kind(...)                        # ["end", "마무리"] → 기록됨
def test_unknown_kind_exit_2(...)
def test_multiline_rejected()
def test_no_session_id_exit_1(...)            # env {} → code 1, 파일 없음, stdout에 "기록됨" 없음
def test_brain_missing_skips(...)             # code 0, "건너뜀 (저장소 없음"
def test_disabled_skips(...)                  # SB_DISABLE_HOOKS=1 → "건너뜀 (수집 꺼짐)"
def test_write_failure_not_reported_as_written(..., monkeypatch)  # append_jsonl이 OSError → code 1, "기록됨" 없음
def test_secret_in_note_redacted(...)
```

- [ ] **Step 2: 실패 확인** — Run: `uv run pytest tests/test_note.py -q` / Expected: import 실패
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 같은 명령 / Expected: all passed
- [ ] **Step 5: Commit** — `git commit -m "feat: sb-note 명령"`

---

### Task 7: 노트 read 사용 기록

**Files:**
- Create: `src/sb/usage.py`
- Modify: `src/sb/hooks.py` (`post-tool-use`의 `Read` 분기)
- Test: `tests/test_usage.py`, `tests/test_hooks.py`

**Interfaces:**
- Consumes: Task 2 `usage_file`, `brain_available`, `fsio.append_jsonl`. Task 4 `run_hook`
- Produces:
  - `EXCLUDED_TOP = ("inbox", "usage", "state", "archive", "reports")`
  - `read_note_id(path: Path, max_bytes: int = 8192) -> Optional[str]`: 첫 줄이 `---`이고 닫는 `---` 안에 `id: <값>` 줄이 있으면 그 값(앞뒤 따옴표 제거), 아니면 None. OSError는 None.
  - `record_read(cfg: Config, path: Path, now: datetime) -> bool`: 아래를 모두 만족할 때만 `{"ts", "id", "event": "read"}`를 덧붙이고 True.
    - `path.resolve()`가 `brain_root.resolve()` 아래에 있다 (링크·`..`를 풀어 비교).
    - 저장소 기준 첫 폴더가 `EXCLUDED_TOP`이 아니다. 숨김 폴더(`.obsidian` 등)도 아니다.
    - 확장자가 `.md`이고 `read_note_id`가 값을 준다.
  - hook: `tool_name == "Read"`이면 `record_read(cfg, Path(tool_input["file_path"]), now)`. 출력 없음. 끄기 규칙과 저장소 없음 규칙은 Task 4와 같다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_base_note_logged(tmp_path):          # brain/base/a.md (id: n-1) → usage/personal-macbook-air.jsonl
    assert json.loads(line) == {"ts": "2026-12-05T10:00:00+09:00", "id": "n-1", "event": "read"}
def test_important_and_projects_logged(...)
def test_excluded_dirs_ignored(...)           # inbox/x.md, archive/y.md, state/z.md, .obsidian/w.md → False
def test_outside_brain_ignored(...)           # tmp_path/"other.md" → False
def test_dotdot_path_outside_ignored(...)     # brain/base/../../other.md → False
def test_no_frontmatter_id_ignored(...)       # important/index.md(frontmatter 없음) → False
def test_quoted_id(...)                       # id: "n-2" → "n-2"
def test_missing_file_false(...)
def test_read_hook_end_to_end(...)            # post_tool_use_read fixture의 file_path를 brain 안 노트로 바꿔 → "" 그리고 usage 1줄
def test_read_hook_brain_missing(...)         # 저장소 없음 → usage 파일 없음
```

- [ ] **Step 2: 실패 확인** — Run: `uv run pytest tests/test_usage.py tests/test_hooks.py -q` / Expected: 새 테스트 실패
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 같은 명령 / Expected: all passed
- [ ] **Step 5: Commit** — `git commit -m "feat: 노트 read 사용 기록"`

---

### Task 8: 세션 시작 때 장기기억·현재 상태·안내 넣기

**Files:**
- Create: `src/sb/project.py`, `src/sb/session_start.py`
- Modify: `src/sb/hooks.py` (`session-start` 분기)
- Test: `tests/test_project.py`, `tests/test_session_start.py`, `tests/test_hooks.py`

**프로젝트 이름 규칙** (설계 "구현 때 정할 것", D71): 작업 폴더에서 위로 올라가며 `.git`을 찾는다.
- `.git`이 폴더면 그 폴더의 상위 폴더 이름.
- `.git`이 파일(worktree)이면 `gitdir: <경로>`를 읽어 `<공통 .git>/worktrees/<이름>` 꼴이면 `<공통 .git>`의 상위 폴더 이름. 그래서 같은 저장소의 worktree는 모두 같은 작업 일지로 모인다.
- `.git`이 없으면 작업 폴더 이름. 작업 폴더가 홈 폴더이거나 `/`이면 None.
- 파일 이름에 못 쓰는 `/`는 `-`로 바꾼다. 2단계 추출도 이 함수로 `projects/<이름>.md`를 정한다.

**Interfaces:**
- Consumes: Task 2 `Config`, `brain_available`. Task 4 `run_hook`
- Produces:
  - `project.project_name(cwd: Path, home: Path = Path.home()) -> Optional[str]`
  - `session_start.CONTEXT_LIMIT = 9500` (Claude Code 상한 10,000자보다 조금 작게)
  - `session_start.SB_GUIDE: str` (아래 원문 그대로)
  - `session_start.current_state(project_file: Path) -> Optional[str]`: `## 현재 상태` 줄부터 다음 `## ` 줄 전까지의 본문(앞뒤 빈 줄 제거). 섹션이 없으면 None.
  - `session_start.build_context(cfg: Optional[Config], cwd: Path, collection_off: bool) -> tuple[str, list[str]]`: (additionalContext, 경고 목록)
    - 컨텍스트는 `SB_GUIDE` → `"\n\n## 장기기억\n" + important/index.md` → `"\n\n## 작업 일지 현재 상태 (<프로젝트>)\n" + 현재 상태` 순이다. 읽지 못한 부분은 빠진다. **안내는 어떤 경우에도 들어간다.**
    - `important/index.md` 없음 → 경고 없이 건너뜀. 읽기 OSError(내려받지 않은 iCloud 파일 포함) → `"Second Brain: 장기기억을 읽지 못해 건너뜀 (<예외 클래스>)"`.
    - 작업 일지가 없거나 섹션이 없으면 조용히 건너뜀. 읽기 OSError는 위와 같은 꼴의 경고.
    - `cfg`가 None(설정 없음) → 안내만, 경고 `"Second Brain: 설정 파일(~/.second-brain/config.json)이 없음"`.
    - 저장소 없음 → 안내만, 경고 `"Second Brain: 저장소(<brain_root>)가 없어 이 세션은 수집·사용 기록을 건너뜀"` (D35, D61).
    - `collection_off`면 안내 맨 끝에 `"- 이 세션은 수집이 꺼져 있다. sb-note를 실행하지 않는다."`를 더한다.
    - 전체가 `CONTEXT_LIMIT`를 넘으면: 현재 상태를 먼저, 그다음 장기기억을 뒤에서부터 줄 단위로 잘라 맞추고, 자른 자리에 `…(잘림)` 한 줄을 넣고, 경고 `"Second Brain: 세션 컨텍스트가 {n}자라 {CONTEXT_LIMIT}자에 맞춰 줄임"`.
  - hook 출력: `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}`. 경고가 있으면 최상위에 `"systemMessage": "\n".join(경고)`. 모든 `source`(startup·resume·clear·compact·fork)에서 같다. 예외가 나도 안내만 든 JSON을 낸다.

**D83 장기기억 항상 넣기 (2026-12-05 사용자 결정, 이 Task에 더함):** 모든 세션에 장기기억이 들어간다. 최신본이 없으면 이 기기가 마지막으로 본 사본을 넣고 사본이라고 표시한다.
- 원본(`important/index.md`, 지금 프로젝트의 `projects/<이름>.md`)은 데몬 스레드에서 **둘 합쳐 3초**(`READ_BUDGET`) 안에 읽는다. 멈춘 마운트에서는 stat도 막히므로 저장소 확인·stat·읽기를 모두 스레드에서 하고 `join(timeout)`으로 기다린다.
- ~~읽기 전에 `os.stat(...).st_flags & 0x40000000`(`SF_DATALESS`)로 아직 내려받지 않은 iCloud 파일인지 본다. 그렇다면 읽지 않는다.~~ **D85(2026-12-07)로 바꿈**: `sb`가 시작할 때 자기 프로세스의 내려받기 정책을 켜므로 dataless 원본도 그냥 읽는다(내려받기를 기다리며 3초 예산 안에서). EDEADLK가 나면(정책을 못 켬) 사본을 넣고 한 번 경고한다.
- 읽으면 로컬 사본을 원자적으로 쓴다: `~/.second-brain/cache/<purpose>/important-index.md`, `~/.second-brain/cache/<purpose>/projects/<이름>.md`. 쓰기 실패는 오류 로그만.
- 내려받지 않음·시간 초과·읽기 오류·저장소 없음이면 사본을 넣고, 블록 첫 줄에 `(로컬 사본: <사본 수정 시각 YYYY-MM-DD HH:MM> 기준. 원본을 읽지 못함)`, `systemMessage`에 `Second Brain: 장기기억 원본을 읽지 못해(<이유>) 로컬 사본(<시각> 기준)을 넣음`. 사본도 없으면 지금처럼 경고만. 9,500자 상한은 사본에도 같다.
- 원본 파일이 정상적으로 없으면(새 brain) 사본을 쓰지도, 지우지도, 넣지도 않는다.
- 막힌 읽기 스레드가 남으면 hook은 stdout을 쓰고 flush한 뒤 `os._exit(0)`으로 바로 끝난다 (테스트: 읽기가 영원히 막혀도 4초 안에 사본이 든 JSON).
- ~~내려받지 않음·시간 초과이고 iCloud 경로면 떼어 낸 python 프로세스(`src/sb/prefetch.py`)가 그 파일을 한 번 읽어 내려받게 한다.~~ **D84(2026-12-06)로 없앰**: Claude Code가 띄운 프로세스는 iCloud 파일을 내려받지 못한다. 대신 원본이 내려받아지지 않았으면 `systemMessage`에 Keep Downloaded 설정 경고를 한 줄 넣는다 (`docs/notes/icloud-download.md`). **D85(2026-12-07)로 다시 바꿈**: 원인은 프로세스마다 정할 수 있는 내려받기 정책이었다. `sb`가 정책을 켜고 직접 내려받는다. Keep Downloaded 경고는 없앴다 (WORKS는 폴더 단위 유지가 없다).

`SB_GUIDE` 원문:

```
## Second Brain
- 결정 순간에 `sb-note <kind> "<한 줄>"`을 다른 명령과 묶지 말고 단독으로 실행한다. 출력이 "sb-note: 기록됨"일 때만 기록된 것이다.
  - decision: 사용자가 결정함 (무엇을, 왜)
  - rejection: 사용자가 추천을 거절함
  - reversal: 사용자가 앞 결정을 번복함
  - scope: 작업 범위를 넓히거나 좁힘
  - mark: 사용자가 어떤 노트를 "이거 중요해"라고 함. `--note <노트 id>` 필수
  - end: 사용자가 세션을 마무리하자고 하거나 끝났다고 함
- 지난 지식·결정·작업 일지가 필요하면 second-brain 스킬로 찾는다.
```

- [ ] **Step 1: 실패하는 테스트 작성**

```python
# tests/test_project.py
def test_git_repo_root_name(tmp_path)         # tmp/second-brain/.git(폴더), cwd tmp/second-brain/src → "second-brain"
def test_worktree_maps_to_main_repo(tmp_path) # .git 파일 "gitdir: <tmp>/second-brain/.git/worktrees/staff-x" → "second-brain"
def test_non_git_uses_folder_name(tmp_path)
def test_home_is_none(tmp_path)               # cwd == home → None

# tests/test_session_start.py
def test_guide_index_and_state(tmp_path):
    # important/index.md "- 패턴 A → 적용할 때", projects/second-brain.md "## 현재 상태\n- 계획 작성\n\n## 일지\n..."
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert ctx.startswith(SB_GUIDE) and "- 패턴 A → 적용할 때" in ctx
    assert "## 작업 일지 현재 상태 (second-brain)\n- 계획 작성" in ctx and "## 일지" not in ctx and warns == []
def test_missing_index_silent(tmp_path)       # ctx == SB_GUIDE, warns == []
def test_unreadable_index_warns(tmp_path, monkeypatch)  # read가 OSError(errno.EDEADLK) → 경고에 "OSError", ctx에 안내 있음
def test_no_config_guide_only()               # build_context(None, ...) → SB_GUIDE, 경고 1개
def test_brain_missing_warns(tmp_path)        # 경고에 "수집·사용 기록을 건너뜀"
def test_collection_off_adds_line(tmp_path)
def test_trims_to_limit(tmp_path):            # 한글 300줄짜리 index(약 15,000자) → len(ctx) <= 9500, "…(잘림)" 있음, SB_GUIDE 전체 있음, 경고에 "줄임"
# tests/test_hooks.py (추가)
def test_session_start_json(...)              # session_start_startup fixture → json.loads 성공, hookEventName "SessionStart"
def test_session_start_system_message(...)    # 저장소 없음 → "systemMessage" 있음
def test_session_start_on_exception_still_guide(..., monkeypatch)  # build_context가 예외 → additionalContext == SB_GUIDE, 오류 로그 1줄
```

- [ ] **Step 2: 실패 확인** — Run: `uv run pytest tests/test_project.py tests/test_session_start.py tests/test_hooks.py -q` / Expected: 새 테스트 실패
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 같은 명령 / Expected: all passed
- [ ] **Step 5: Commit** — `git commit -m "feat: 세션 시작 때 장기기억과 현재 상태 넣기"`

---

### Task 9: `sb roots`와 검색 스킬

**Files:**
- Create: `skill/second-brain/SKILL.md`
- Modify: `src/sb/cli.py` (`roots` 하위 명령)
- Test: `tests/test_cli_roots.py`

**Interfaces:**
- Consumes: Task 2 `load_config`, `brain_available`, `search_roots`
- Produces: `sb roots`: 검색 범위 경로를 한 줄에 하나씩 출력하고 0. 첫 줄은 `# brain: <brain_root> (<purpose>)`. 설정 없음 → stderr `sb roots: 설정 파일이 없음`, 1. 저장소 없음 → stderr `sb roots: 저장소가 없음: <경로>`, 1.

SKILL.md (frontmatter `name: second-brain`, description: "Second Brain 노트(지난 결정, 패턴, 교정, 배운 지식, 프로젝트 작업 일지)를 찾을 때 사용. 사용자가 전에 정한 것·했던 방식·기억해 둔 것을 묻거나, 작업에 지난 결정이 필요할 때."). 본문 규칙:
1. `sb roots`를 실행해 검색 범위를 얻는다(`base/`, `important/`, `projects/`). 실패하면 그 메시지를 사용자에게 알리고 멈춘다. 상대 brain이나 다른 경로는 찾지 않는다 (D58).
2. 검색어를 3–5개로 바꾼다(동의어, 영문 표기, 줄임말, 한국어·영어). 각 변형으로 `rg -i -l --glob '*.md' -e <변형> <범위들>`을 돌린다. `inbox/`, `archive/`는 범위에 없으므로 찾지 않는다 (D24, D34).
3. 그래도 없으면 `<brain>/base/index.md`와 `<brain>/topics/<태그>.md`를 읽는다.
4. 찾은 노트는 Read 도구로 연다. 그래야 사용 기록이 남는다 (D43). `cat`·`rg` 출력만으로 내용을 쓰지 않는다.
5. 노트를 새로 만들지 않는다. 새 노트는 중앙 루틴이 만든다. 사용자가 고쳐 달라고 한 노트만 고친다 (D61).
6. 사용자가 찾은 노트를 "이거 중요해"라고 하면 `sb-note mark "<이유>" --note <id>`를 실행한다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_roots_lists_existing(tmp_path, capsys)   # base/, projects/만 있음 → 0, 두 경로 줄, 첫 줄 "# brain:"
def test_roots_no_config(capsys)                  # 1, stderr "설정 파일이 없음"
def test_roots_brain_missing(tmp_path, capsys)    # 1, stderr "저장소가 없음"
def test_skill_frontmatter():                     # skill/second-brain/SKILL.md 첫 블록에 "name: second-brain"과 description 있음
```

- [ ] **Step 2: 실패 확인** — Run: `uv run pytest tests/test_cli_roots.py -q` / Expected: 실패
- [ ] **Step 3: 구현과 SKILL.md 작성**
- [ ] **Step 4: 통과 확인** — 같은 명령 / Expected: all passed
- [ ] **Step 5: Commit** — `git commit -m "feat: sb roots와 검색 스킬"`

---

### Task 10: 설치기

**설치본 제안** (D64, 설계 "구현 때 정할 것"): `~/.second-brain/app`은 GitHub `seongmin221/second-brain`의 **clone**이고 `origin/main`을 detached로 checkout한다. 개발은 개발 폴더에서 브랜치로 하고 `main`에 합친 것만 설치본에 들어간다. worktree 대신 clone을 고른 이유: 기기·계정마다 개발 폴더가 없을 수 있고(MacBook Pro, Mac mini · user), 개발 폴더의 git 상태와 설치본이 서로 묶이지 않는다. 첫 푸시 전에는 `--source <개발 폴더 경로>`로 로컬에서 clone한다.

**Files:**
- Create: `src/sb/install.py`, `scripts/install-app.sh`
- Modify: `src/sb/cli.py` (`install` 하위 명령)
- Test: `tests/test_install.py`

**Interfaces:**
- Consumes: Task 2 `Config`, `fsio.atomic_write_text`
- Produces:
  - `SB_MARKER = "/.local/bin/sb hook "`: settings.json에서 sb hook 항목을 알아보는 문자열
  - `BRAIN_DIRS = ("inbox", "base", "important", "projects", "topics", "reports", "usage", "state", "archive/inbox", "archive/versions")`
  - `merge_settings(settings: dict, sb_bin: Path) -> dict`: 입력을 고치지 않고 새 dict. 먼저 command에 `SB_MARKER`가 든 hook을 모두 지우고(빈 항목도 지움) 다시 더한다.
    - `UserPromptSubmit`: `[{"hooks": [{"type": "command", "command": f"{sb_bin} hook user-prompt", "timeout": 10}]}]`
    - `PreToolUse`: `{"matcher": "Read", "hooks": [... "hook pre-tool-use" ..., "timeout": 10]}` (D85: brain 안 dataless 파일을 Read 전에 내려받음)
    - `PostToolUse`: `{"matcher": "AskUserQuestion|Read", "hooks": [... "hook post-tool-use" ..., "timeout": 10]}`
    - `Stop`: `{"hooks": [... "hook stop" ..., "timeout": 10]}`
    - `SessionStart`: `{"hooks": [... "hook session-start" ..., "timeout": 10]}` (matcher 없음: startup·resume·clear·compact·fork 모두)
    - `permissions.allow`에 `"Bash(sb-note:*)"`, `"Bash(sb roots)"` (없을 때만)
  - `init_brain(brain_root: Path) -> list[str]`: `brain_root`의 상위 폴더가 없으면 `InstallError`(WORKS 미마운트 등). 있으면 `brain_root`와 `BRAIN_DIRS`를 만들고, 없을 때만 `important/index.md` = `"# 장기기억\n\n<!-- 중앙 루틴이 만든다. 손으로 고치지 않는다 (D22). -->\n"`, `base/index.md` = 같은 꼴(`# 단기기억`)을 만든다. 이미 있는 파일은 건드리지 않는다.
  - `link(src: Path, dst: Path) -> str`: `dst`가 없거나 링크면 (다시) 건다. 링크가 아닌 파일·폴더면 `InstallError`.
  - `install(app: Path, cfg: Config, home: Path, now: datetime, force_config: bool = False) -> list[str]`: 한 일을 한 줄씩 돌려준다. 순서:
    1. `home/.second-brain/config.json`: 없으면 쓴다. 있고 내용이 다르면 `force_config` 없이는 `InstallError`. 비교는 install이 정하는 값(`purpose`, `device`, `brain_root`)만 한다. 다시 쓸 때(`force_config` 포함)도 기존 파일의 `messenger`와 1단계가 모르는 키는 그대로 이어 쓴다. 기존 파일이 깨져 있으면 `force_config`일 때만 새로 쓴다 (2026-12-05 리뷰 뒤 사용자 결정). `home/.second-brain/{logs,run}`을 만든다.
    2. `init_brain(cfg.brain_root)` — 폴더는 `mkdir(parents=True, exist_ok=True)`로 만든다. Task 11 첫 설치에서 iCloud 경로의 같은 폴더가 동시에 만들어져 실패했기 때문이다 (2026-12-05).
    3. 링크: `home/.local/bin/sb` → `app/bin/sb`, `home/.local/bin/sb-note` → `app/bin/sb-note`, `home/.claude/skills/second-brain` → `app/skill/second-brain`
    3-1. (D83) 장기기억 원본을 한 번 읽어 로컬 사본을 만든다(있을 때). ~~`important/index.md`가 아직 내려받지 않은(dataless) 파일이면 한 일 목록에 "경고: Finder에서 brain 폴더를 '다운로드 상태 유지(Keep Downloaded)'로 설정하세요"를 넣는다.~~ (D85) 읽다가 EDEADLK가 나면 한 일 목록에 내려받기 막힘 경고를 넣는다. 설치는 실패시키지 않는다.
    4. `home/.claude/settings.json`을 `settings.json.bak-<YYYYmmddHHMMSS>`로 복사한 뒤 `merge_settings(…, home/".local/bin/sb")` 결과를 `indent=2, ensure_ascii=False`로 원자적으로 쓴다. 파일이 없으면 `{}`에서 시작한다.
    - 1–3 중 하나라도 실패하면 settings.json은 바꾸지 않는다.
  - CLI: `sb install --purpose <personal|work> --device <이름> --brain-root <경로> [--force-config]`. `app`은 `bin/sb`의 링크를 푼 위치의 상위 폴더.
  - `scripts/install-app.sh [--source <git URL 또는 경로>] -- <sb install 인자>`: 기본 source는 `https://github.com/seongmin221/second-brain.git`. `~/.second-brain/app`이 없으면 clone, 있으면 `git -C app fetch origin`. 그다음 `git -C app checkout --detach origin/main` 후 `app/bin/sb install <인자>`. 설치본에 커밋 안 된 변경이 있으면 멈춘다. 갱신은 같은 스크립트를 다시 실행한다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
EXISTING = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "~/.claude/scripts/recap.sh"}]}],
                      "Stop": [{"hooks": [{"type": "command", "command": "notify.sh"}]}]},
            "permissions": {"allow": ["Bash(git status:*)"]}}
def test_merge_keeps_existing_and_adds_sb():
    out = merge_settings(EXISTING, Path("/h/.local/bin/sb"))
    stop_cmds = [h["command"] for e in out["hooks"]["Stop"] for h in e["hooks"]]
    assert "notify.sh" in stop_cmds and "/h/.local/bin/sb hook stop" in stop_cmds
    assert out["hooks"]["PostToolUse"][0]["matcher"] == "AskUserQuestion|Read"
    assert {"Bash(sb-note:*)", "Bash(sb roots)", "Bash(git status:*)"} <= set(out["permissions"]["allow"])
    assert len(EXISTING["hooks"]["SessionStart"]) == 1      # 입력은 그대로
def test_merge_is_idempotent():               # merge(merge(x)) == merge(x)
def test_install_creates_everything(tmp_path) # home·brain을 tmp_path 아래에 → BRAIN_DIRS, 시드 2개, 링크 3개, config.json, 백업 파일
def test_install_keeps_existing_index(tmp_path)    # important/index.md "기존" → 그대로
def test_install_refuses_non_link(tmp_path)        # home/.local/bin/sb가 일반 파일 → InstallError, settings.json 안 바뀜
def test_install_refuses_different_config(tmp_path)  # 다른 purpose의 config.json → InstallError (force_config면 덮음)
def test_init_brain_parent_missing(tmp_path)       # brain_root 상위 폴더 없음 → InstallError, 아무것도 안 만듦
```

- [ ] **Step 2: 실패 확인** — Run: `uv run pytest tests/test_install.py -q` / Expected: import 실패
- [ ] **Step 3: `install.py`, CLI, `install-app.sh` 구현**
- [ ] **Step 4: 전체 테스트** — Run: `uv run pytest -q` / Expected: all passed
- [ ] **Step 5: 3.9 확인** — Run: `/usr/bin/python3 --version && /usr/bin/python3 -c 'import sys; sys.path.insert(0, "src"); import sb.cli, sb.hooks, sb.note, sb.install'` / Expected: `Python 3.9.x`, 오류 없음
- [ ] **Step 6: Commit** — `git commit -m "feat: 설치기"`

---

### Task 11: 이 기기에 설치하고 실제 세션으로 확인

코드 변경은 없다. 사용자의 `~/.claude/settings.json`과 brain 저장소에 쓰는 단계라, **Step 1 전에 사용자에게 무엇을 어디에 쓰는지 보여 주고 승인을 받는다.** 첫 기기는 개발 기기인 MacBook Air · user(개인용)다. 다른 기기는 같은 절차를 그 기기의 값으로 반복한다(별도 세션).

- [ ] **Step 1: 값 확인.** 사용자에게 묻는다: 기기 이름(예: `macbook-air`), 개인용 brain 경로. 설계는 "iCloud의 `second-brain`"이라고만 적는다. 후보는 `~/Library/Mobile Documents/com~apple~CloudDocs/second-brain`(iCloud Drive)와 `~/Library/Mobile Documents/iCloud~md~obsidian/Documents/second-brain`(Obsidian iCloud 폴더)이다. 회사용 기기라면 WORKS 폴더 아래 `second-brain`이다.
- [ ] **Step 2: 설치** — Run: `scripts/install-app.sh --source ~/Desktop/personal/ai/second-brain -- --purpose personal --device <이름> --brain-root "<경로>"` (푸시 뒤에는 `--source` 생략) / Expected: 한 일 목록, exit 0. `jq '.hooks | keys' ~/.claude/settings.json`에 `PostToolUse`, `PreToolUse`, `SessionStart`, `Stop`, `UserPromptSubmit`가 있고, 기존 hook이 그대로 있다.
- [ ] **Step 3: 내려받기 확인 (D85, 수동 설정 없음).** ~~사용자에게 Finder에서 brain 폴더를 "내려받아 둔 상태 유지(Keep Downloaded)"로 고정해 달라고 부탁한다 (D22).~~ 새 세션의 SessionStart `systemMessage`에 "내려받지 못함(EDEADLK)"이 없고, `sb roots`의 stderr가 비어 있는지 본다. 다른 기기가 쓴 노트가 있으면 Read 도구로 열어 내용이 나오는지 본다.
- [ ] **Step 4: 비대화형 확인**

```bash
cd "$(mktemp -d)" && claude -p 'Second Brain 안내에 있는 sb-note kind 여섯 개를 쉼표로만 답한 뒤 sb-note decision "설치 확인"을 실행해.'
```
Expected:
- 답에 `decision, rejection, reversal, scope, mark, end`가 있다.
- `<brain>/inbox/<session_id>.jsonl`에 `user`, `note`(note_kind `decision`), `assistant` 항목이 있다.
- `~/.second-brain/logs/hook-errors.log`가 없거나 비어 있다.

- [ ] **Step 5: 대화형 확인 (사용자 참여).** 사용자가 새 세션에서 AskUserQuestion 질문에 한 번 답하고, `important/`에 `id`가 있는 테스트 노트를 하나 만들어 Claude에게 "second-brain 스킬로 그 노트 찾아 줘"라고 한다. Expected: 수집함에 `qa` 항목, `usage/<purpose>-<device>.jsonl`에 그 id의 `read` 한 줄.
- [ ] **Step 6: 꺼짐 확인** — Run: `cd ~/.second-brain/run && SB_DISABLE_HOOKS=1 claude -p '안녕'` 뒤 `inbox/` 파일 수를 센다 / Expected: Step 5 뒤와 같다.
- [ ] **Step 7: 정리.** Step 4–6에서 생긴 확인용 수집함 파일·테스트 노트·usage 줄을 사용자에게 보여 주고, 승인을 받은 뒤 지운다.

---

## 이 계획이 정한 것 (설계 "구현 때 정할 것" 중 1단계 몫)

| 항목 | 정한 것 |
| --- | --- |
| 기술 스택 | Python 3.9 표준 라이브러리(`/usr/bin/python3`), pytest는 개발용 |
| 설정 파일 | `version`, `purpose`, `device`, `brain_root`, `messenger`(1단계는 `null`) |
| Stop hook | `last_assistant_message`를 쓴다. Task 1 판정에 따라 transcript 대안을 더하거나 사용자에게 묻는다 |
| 루틴 세션 제외 | `SB_DISABLE_HOOKS=1` 또는 `~/.second-brain/` 아래 작업 폴더 |
| 설치본 | GitHub clone, `origin/main` detached, `scripts/install-app.sh`로 설치·갱신 |
| 프로젝트 이름 | git 저장소 최상위 폴더 이름(worktree는 본 저장소 이름), 아니면 작업 폴더 이름 |
| 스킬 이름 | `second-brain` |
| SessionStart 상한 | Claude Code `additionalContext` 상한 10,000자 안(9,500자)으로 줄여 넣는다 |

## 2단계 이후로 넘기는 것

- 장기기억 인덱스 200줄 상한과 별도로 **10,000자 상한**이 있다. 3단계의 인덱스 재생성은 인덱스와 현재 상태를 합쳐 9,500자 안에 맞춰야 한다. 설계 문서에 반영할지 사용자에게 확인한다.
- `qa`의 답 위치, Stop의 도구 호출 사이 글 포함 여부는 Task 1 결과(`docs/notes/hook-inputs.md`)를 2단계 추출이 참고한다.
