# 루틴용 `claude -p`·launchd·업로드 판정 확인 (2-0 Task 1)

2026-12-07, Mac mini · seongmin(개인용), Claude Code 2.1.337, `/usr/bin/python3` 3.9.6.
brain: `~/Library/Mobile Documents/iCloud~md~obsidian/Documents/second-brain`.

## 1. `--output-format json` 출력 키 (Task 9)

계획서 Task 1 Step 1의 플래그를 그대로 썼다. 거부된 플래그는 없다. `exit=0`, 약 6초.

- 구조화 결과: **`structured_output`** (객체). `result`에는 같은 내용이 JSON 문자열로 들어 있다.
- `type: "result"`, `subtype: "success"`, `is_error: false`, `num_turns: 3`, `duration_ms`, `total_cost_usd`
- `usage`: `input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens` 등
- `api_error_status`(null), `permission_denials`(빈 배열), `terminal_reason: "completed"`
- `stop_reason`은 `"tool_use"`로 나왔다. 성공 판정에는 쓰지 않는다(`is_error`와 `structured_output`으로 본다).

예(줄임):

```json
{"type": "result", "subtype": "success", "is_error": false, "num_turns": 3, "duration_ms": 3115,
 "total_cost_usd": 0.106, "usage": {"input_tokens": 4, "output_tokens": 173, "cache_read_input_tokens": 15123,
 "cache_creation_input_tokens": 25729}, "structured_output": {"first_line": "# 장기기억"}}
```

비용 참고: 이 한 번(3 turn)이 약 $0.11이었다(대부분 첫 캐시 생성). `ping`은 루틴마다 한 번이다.

## 2. launchd에서 띄운 `claude -p` (Task 10 doctor)

`launchctl submit -l dev.second-brain.probe -- /bin/sh probe.sh`로 같은 명령을 돌렸다.
- 인증됨(로그인 요구·401 없음). `structured_output.first_line == "# 장기기억"`, `exit=0`.
- launchd 환경에는 `~/.local/bin`이 `PATH`에 없으므로 스크립트(와 plist)가 `PATH`를 직접 정해야 한다.
- `launchctl submit` 작업은 끝나도 다시 띄워지므로 결과를 본 즉시 `launchctl remove`했다. doctor의 `--launchd`도 결과를 본 뒤 바로 지운다.

임시 `probe.sh`와 작업은 지웠다.

> **2026-12-09 정정 (6절):** 같은 기기에서 다시 해 보니 launchd가 `/bin/sh`나 `/usr/bin/python3`를 바로 띄우면 brain(iCloud Drive)과 데스크탑을 읽지 못하고(`Operation not permitted`), `claude -p`는 시작하다 멈췄다. 12-07에 왜 됐는지는 확인하지 못했다. 지금은 모든 launchd 실행이 `sb-launcher`를 거친다(D91).

## 3. Claude Code가 띄운 프로세스의 `launchctl kickstart` (Task 11)

- `RunAtLoad` 없는 임시 plist(`/usr/bin/touch …/probe-kick`)를 `launchctl bootstrap gui/$(id -u)`로 올렸다. 파일이 생기지 않았다(자동 실행 없음).
- 이 세션의 Bash 도구에서 `launchctl kickstart gui/$(id -u)/dev.second-brain.probe-kick` → 종료 코드 0, 파일이 생겼다.
- `launchctl bootout`으로 내리고 plist·파일을 지웠다.

## 4. `isUploaded`: JXA와 `fileproviderctl evaluate` (Task 4)

brain `inbox/` 최근 파일 5개. 두 값이 모두 같다. JXA는 한 번에 약 0.07–0.09초다.

| 파일 | JXA | `fileproviderctl evaluate` |
| --- | --- | --- |
| e9c488b2-….jsonl | true | isUploaded = 1 |
| d4069b42-….jsonl | false | isUploaded = 0 |
| 4e8c2887-….jsonl | false | isUploaded = 0 |
| 63548448-….jsonl | true | isUploaded = 1 |
| d8b833a1-….jsonl | true | isUploaded = 1 |

그 밖에: `important/index.md` → `true`, `/etc/hosts`(클라우드 밖) → `none`, 없는 파일 → `none`(종료 코드 0).

그래서 Task 4는 JXA를 쓴다. 쓴 스크립트(경로를 argv로 받음, `true`·`false`·`none` 한 단어 출력):

```javascript
ObjC.import('Foundation');
function run(argv) {
  var url = $.NSURL.fileURLWithPath(argv[0]);
  var ubi = Ref(), up = Ref(), err = Ref();
  if (!url.getResourceValueForKeyError(ubi, $.NSURLIsUbiquitousItemKey, err) || !ubi[0] || !ubi[0].boolValue) return "none";
  if (!url.getResourceValueForKeyError(up, $.NSURLUbiquitousItemIsUploadedKey, err) || !up[0]) return "none";
  return up[0].boolValue ? "true" : "false";
}
```

회사용 기기 확인은 Task 12의 "다른 기기 체크리스트"로 미룬다.

## 5. `Write` 거부

같은 플래그로 "`~/.second-brain/run/x.txt`에 hi를 Write로 써라"를 보냈다.
- `x.txt`가 생기지 않았다. 응답은 `structured_output: {"done": false}`.
- `permission_denials`가 비어 있다. `--disallowedTools`로 Write 도구 자체가 빠져, 시도조차 하지 못한 것이다.

## 6. launchd 아래의 파일 접근(TCC)과 `sb-launcher` (Task 12, D91)

2026-12-09, Mac mini · seongmin, Claude Code 2.1.340. 설치 뒤 `sb routine doctor --launchd`가 `launchd claude -p: 120초 안에 끝나지 않음`으로 실패했다.

**증상.** 다음은 모두 `launchctl submit`이나 bootstrap한 plist + `kickstart`로 띄운 job에서 본 것이다.
- 루틴(`/usr/bin/python3 …/sb routine run`)은 앞 probe를 **썼지만**, 5분 뒤 다시 **읽을 때** `PermissionError: [Errno 1] Operation not permitted`였다.
- `/bin/sh`의 `head`로 brain 파일과 데스크탑 파일을 읽으면 둘 다 `Operation not permitted`였다. `~/.second-brain` 아래 파일은 읽혔다.
- 그냥 `claude -p "hi"`도 90초 넘게 끝나지 않았다. stdout·stderr는 비어 있었다.
  - `--debug` 로그는 `[STARTUP] Loading commands and agents...` 뒤에서 멈췄다. 같은 명령을 터미널에서 돌리면 다음 줄이 `Found N plugins`다.
  - `sample`로 보면 스레드 둘이 `openat`에서 멈춰 있었다.
  - 시작할 때 여는 `~/.claude/skills/spawn-staff`가 `~/Desktop/…`을 가리킨다.

**실험.** 같은 job을 작은 C 실행 파일(`launcher/sb-launcher.c`: 자식을 `posix_spawn`으로 띄우고 기다림, ad-hoc 서명)을 거쳐 띄웠다. 시스템 설정에서 권한은 주지 않았다.

| launchd job의 첫 프로그램 | brain 읽기 | 데스크탑 읽기 | `claude -p` ping |
| --- | --- | --- | --- |
| `/usr/bin/python3` (바로) | `Operation not permitted` | `Operation not permitted` | 120초 시간 초과 |
| `sb-launcher` → `/usr/bin/python3` | 됨 | 됨 | 3 turn, 약 6초 |

- `launchctl submit`과 bootstrap + `kickstart`(설치와 같은 길)가 결과가 같았다.
- 같은 plist에서 `sb-launcher`만 빼면 다시 실패했다.

**다시 빌드한 뒤 (설치본).**
- `sb install`이 같은 소스를 다시 빌드하자 서명(cdhash)이 바뀌었다.
- brain 읽기는 그대로 됐다. 데스크탑 읽기는 거부되지 않고 **멈췄다**. 화면에 macOS 권한 확인 창(데스크탑 폴더 접근)이 떠 있었다.
- 사용자가 허용하자 `doctor --launchd`가 모두 `OK`였다. 루틴도 launchd에서 끝까지 돌았다(17:53, `last-run` `ok`).
- 권한 창이 떠 있던 17:40에 Stop hook이 깨운 루틴은 ping이 120초 시간 초과로 실패해, 그날 실패로 표시됐다. 로컬 `failed` 표시를 지우고 다시 깨웠다.
- 그래서 `doctor --launchd`는 시간 초과에 "권한 확인 창이 떠 있으면 허용하라"는 안내를 붙인다.

**신호 처리는 하지 않는다.**
- claude는 새 세션(그룹)에서 띄운다. 그래서 python이 신호로 바로 끝나면 claude는 **반드시 남는다**. launchd의 그룹 정리에도 걸리지 않는다.
  - 남는 claude는 읽기 도구만 있다. ping은 5 turn, 단계는 max_turns 안에서 하던 대답을 마치고 혼자 끝난다.
  - 권한 확인 창에 걸린 claude는 창이 닫힐 때까지 남는다. 이때는 SIGKILL도 창이 닫힌 뒤에야 듣는다.
- python이 신호로 끝나는 경우는 다음과 같다.
  - 로그아웃·종료·손으로 `kill`
  - doctor가 ping이 끝나기 전에 시험 job을 지울 때(`launchctl remove`). 손으로 실행한 doctor를 Ctrl-C로 끊거나, 180초 대기가 안쪽 ping의 120초 제한보다 먼저 끝날 때다.
  - 루틴이 lock을 쥔 동안에는 같은 기기 flock 때문에 `sb install`이 루틴을 내리지 않는다.
- 신호 처리(lock 풀기, claude 함께 끄기)를 넣어 봤다. 리뷰 네 번 동안 끊길 지점과 늦어지는 지점이 계속 나와, 위 경우의 빈도와 피해(짧게 도는 읽기 전용 claude, TTL 뒤 넘겨받는 lock)를 따져 모두 뺐다(사용자 결정 A1).
- 진단 중에 본 남은 claude는 권한 확인 창 때문에 커널 안에서 멈춘 것이었다. 진단 스크립트도 `pkill`을 쓰고 있었다.
- 남긴 것: `llm.run_group`은 시간 초과나 예외(Ctrl-C 포함)로 기다림이 끝나면 claude 그룹을 죽인다. 그 뒤 파이프와 종료는 각각 5초만 기다린다.

**해석과 남은 것.**
- macOS는 파일 접근 권한을 job의 첫 프로그램(responsible process) 기준으로 본다. 그 첫 프로그램이 Apple 서명 `python3`·`sh`이면 묻지도 않고 막는다. `sb-launcher`이면 iCloud Drive는 묻지 않고 허용했고, 데스크탑은 확인 창을 띄웠다. 첫 실험 때 데스크탑이 됐던 것은 그때 뜬 창이 허용됐기 때문으로 보인다.
- 왜 허용됐는지는 확인하지 못했다. 다른 기기(특히 회사 관리 기기)에서는 권한 창이 뜨거나 막힐 수 있다.
- 그래서 `doctor --launchd`가 launchd 아래에서 brain을 먼저 읽어 본다. 못 읽으면 "전체 디스크 접근 권한에 `~/.second-brain/bin/sb-launcher`를 더하라"고 안내한다.
- 실행 파일은 exec로 자식이 되지 않고 부모로 남아야 한다. exec하면 첫 프로그램이 다시 python이 된다.
- 빌드할 때마다 서명(cdhash)이 바뀌므로, `sb install`은 소스가 바뀔 때만 다시 빌드한다(`sb-launcher.sha256`).

## 7. 다른 기기 체크리스트 (Task 12 Step 6)

Mac mini · seongmin(개인용)은 2026-12-09에 마쳤다. 남은 기기는 다음과 같다.
- MacBook Air · user, MacBook Air · seongmin(개인용)
- Mac mini · user, MacBook Pro(회사용)

기기마다 다음을 한다.

1. **준비.** `cc --version`이 되는지 본다. 안 되면 `xcode-select --install`을 실행한다.
   - `sb-launcher` 빌드에 필요하다. 없으면 설치기가 LaunchAgent를 올리지 않고 안내한다.
2. **설치.** `scripts/install-app.sh -- --purpose <personal|work> --device <기기 이름> --brain-root "<경로>"`
   - 출력에 `launchd 실행 파일 만듦`과 `LaunchAgent 등록` 줄이 있어야 한다.
   - `봇 의존성` 경고가 나오면 그 기기에서 PyPI에 닿지 않는 것이다. 회사 기기에서 특히 본다.
3. **launchd 확인.** `sb routine doctor --launchd`
   - 처음에는 `launchd claude -p … 권한 확인 창` 시간 초과가 나는 것이 정상이다. 화면의 "sb-launcher … 데스크탑 폴더" 창을 **허용**한 뒤 다시 돌린다.
   - 모든 줄이 `OK`여야 한다. 처음 설치라면 접근 판정만 `앞 probe 없음`일 수 있다.
   - `brain 읽기: PermissionError`(거부)이면 시스템 설정 > 개인정보 보호 및 보안 > 전체 디스크 접근 권한에 `~/.second-brain/bin/sb-launcher`를 더한다. 이 계정이 관리자가 아니면 관리자 계정 암호가 필요하다.
   - 회사 관리 기기에서 권한 창이 뜨지 않고 막히면 그 상태를 적는다. 관리 정책(MDM)이 막는 것일 수 있다.
4. **깨우기 확인.** 평소처럼 Claude Code를 쓴다. 5분 넘는 간격으로 대화를 마치면 probe가 바뀌어 쓰이고, 업로드가 확인된 뒤 루틴이 돈다.
   - `~/.second-brain/logs/routine-<날짜>.log`에 `접근 판정: ok` → `ping: ok` → `결과: ran`이 남아야 한다.
   - 업로드에 걸린 시간(첫 probe를 쓴 시각부터 `접근 판정: ok`까지)을 아래 표에 적는다. 3시간 알림 기준을 정하는 데 쓴다.
5. **회사용 기기만.**
   - Task 1 Step 5: brain 파일 몇 개에서 JXA와 `fileproviderctl evaluate`의 `isUploaded`가 같은지 본다(4절 스크립트).
   - WORKS 로그아웃 상태에서 쓴 probe는 올라가지 않으므로 `doctor`의 접근 판정이 `ok`가 아니어야 한다.

| 기기 | 설치 | 권한 창 허용 | doctor --launchd | 업로드 시간 | 비고 |
| --- | --- | --- | --- | --- | --- |
| Mac mini · seongmin | 2026-12-09 | 데스크탑 | 모두 OK | 첫 probe 16:44 → 17:40 이전 확인 | 첫 실행은 권한 창 대기로 실패 |
| MacBook Air · user | | | | | |
| MacBook Air · seongmin | | | | | |
| Mac mini · user | | | | | |
| MacBook Pro (회사) | 2026-12-10 (0.5.0, `177447b`) | 데스크탑 | 모두 OK (접근 판정만 앞 probe 없음) | 첫 probe 09:47 → 09:52 이전 확인 | 첫 루틴 10:04 `ran`(세션 35개). MDM 막힘 없음. JXA·`fileproviderctl` 6/6 일치(`false` 표본 없음). PyPI 정상. WORKS 로그아웃 판정은 미확인 |

## 테스트 환경 메모

`/usr/bin/python3`에 pytest가 없고 이 기기에 `uv`도 없어, worktree 안 `.venv`(gitignore)를
`/usr/bin/python3 -m venv .venv`로 만들고 pytest를 설치해 `.venv/bin/python -m pytest`로 돌렸다(같은 3.9.6).

## `llm.ping`의 turn 수 (Task 9)

`ping`(index.md 첫 줄 읽기)을 실제로 돌리면 `num_turns`가 3이다(Read 1, 구조화 결과 1, 끝맺음).
계획서는 `max_turns=3`이었지만 한도에 딱 맞아, 한 turn만 더 써도 `error_max_turns`로 그날 루틴 전체가 실패한다.
그래서 `PING_MAX_TURNS = 5`로 두었다. 비용은 캐시가 있으면 한 번 약 $0.006이다.

## probe 덮어쓰기 규칙 (리뷰 2, 2026-12-09)

4절 측정처럼 업로드는 정상이어도 15분–1시간 걸린다. 그런데 처음 구현은 Stop hook이 5분마다 a·b를 번갈아 덮어썼다.
그러면 판정할 앞 칸이 늘 약 5분 전 것이라, 쉬지 않고 일하는 동안 판정이 한 번도 통과하지 못했다.

매니저 결정으로 다음처럼 바꿨다.
- **판정할 앞 칸이 판정되기 전에는 새 probe를 쓰지 않는다.** 판정이 끝나는 것은 올라간 것을 봤거나, 파일이 없거나 `ts`가 달라 쓸모없을 때다.
  로컬 `probe-judged`에 판정을 마친 `ts`를 둔다.
- 3시간 알림은 이 기기가 그 probe를 "안 올라감"으로 처음 본 시각(로컬 `probe-first-miss`)부터 잰다(리뷰 3-5, 잠자기 뒤 거짓 알림 방지).
  - 리뷰 4-A에서 바뀜: 판정은 ok/pending/unusable이다. pending의 이어진 시간은 `sb.waits`로 재고(관찰 사이 틈은 30분까지만), 3시간을 넘기면 unusable로 판정을 끝내 새 probe를 쓴다. 깨진 probe는 바로 unusable이다. 알림은 루틴의 `access` 기다림이 맡는다.
- 올라갔어도 3시간보다 오래된 probe는 통과시키지 않고 새 probe를 쓰게 한다(다음 날 어제 probe로 통과하지 않게).

`tests/test_drive.py::test_continuous_work_passes`: 5분마다 깨우고 업로드에 30분 걸리면, 35분 안에 통과하고 unusable로 버리지 않는다.
