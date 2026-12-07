# iCloud·WORKS 내려받기 (D83 §3, D84, D85)

2026-12-05, MacBook Air · user, macOS 26.2 (25C56).

## brctl download: 이 기기에 없음

부작용 없는 도움말로만 확인했다.

- `which brctl` → `/usr/bin/brctl`
- `brctl help`의 명령 목록: `diagnose`, `log`, `dump`, `status`, `accounts`, `quota`, `monitor`, `spotlight`. **`download`(와 `evict`)가 없다.** 예전 macOS에 있던 `brctl download <경로>`는 이 버전에서 쓸 수 없다.
- `fileproviderctl` 도움말에도 내려받기(materialize, download) 명령이 없다.

## 내려받기 요청은 하지 않는다 (D84, 2026-12-06) — D85로 바뀜

처음(결정 B, 2026-12-05)에는 SessionStart가 원본을 못 읽으면 떼어 낸 python 프로세스가 그 파일을 한 번 읽어 내려받게 했다 (`src/sb/prefetch.py`). 실제 기기에서 이것이 작동하지 않아 없앴다.

2026-12-06, MacBook Air · user에서 확인한 것:
- Mac mini가 쓴 수집함 파일(dataless, `st_flags` 0x40000060)을 Claude Code가 띄운 프로세스(Bash 도구, 샌드박스 끔 포함)에서 읽으면 곧바로 `OSError(11, 'Resource deadlock avoided')`가 난다. 기다려도 내려받지 않는다.
- 같은 파일을 일반 터미널에서 `head`로 읽으면 내려받아지고 내용이 나온다.
- hook도 Claude Code가 띄우므로, hook에서 떼어 낸 프로세스도 같은 제한을 받는다고 본다. 그래서 그 내려받기 요청은 아무 일도 하지 않았다.

D84 때 방식 (D85로 바뀜):
- 최신본 보장은 brain 폴더의 Finder "다운로드 상태 유지(Keep Downloaded)" 설정이 맡는다. 설치기가 끝에 확인해 경고한다.
- SessionStart는 원본이 dataless면 로컬 사본을 넣고, `systemMessage`에 Keep Downloaded 설정 경고를 한 줄 더한다. 시간 초과·읽기 오류에는 이 경고를 붙이지 않는다 (원인이 다를 수 있다).
- Claude Code 밖에서 내려받는 LaunchAgent는 기기마다 백그라운드 작업이 늘어 만들지 않았다. Keep Downloaded가 켜져 있으면 필요 없다.

## sb가 직접 내려받는다 (D85, 2026-12-07)

2026-12-07, MacBook Pro(회사용), macOS 26.7.3에서 원인을 찾았다.

- macOS는 프로세스마다 dataless 파일 내려받기 정책을 둔다 (`setiopolicy_np(IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES=3, IOPOL_SCOPE_PROCESS=0, …)`). Claude Code가 띄운 프로세스는 이 값이 1(OFF)이라 dataless 파일을 열면 EDEADLK가 난다. 샌드박스를 꺼도 같고, `launchctl submit`으로 launchd가 띄운 프로세스도 1이었다.
- 프로세스가 스스로 2(ON)로 바꾸면 같은 파일이 내려받아지며 열린다. 이 값은 fork·exec 뒤 자식에게도 이어진다.
- 한 번 내려받은 파일은 정책이 꺼진 프로세스(Claude Code의 Read 도구, Bash의 rg)에서도 열린다.
- WORKS드라이브(NEW WORKS Drive Explorer 4.7.0)의 "항상 내 PC에 유지"는 **파일 전용**이다(확장 Info.plist 규칙이 폴더를 뺀다). 그래서 D84의 "brain 폴더 Keep Downloaded"는 회사용 brain에서 쓸 수 없었다.

지금 방식:
- `sb`는 시작할 때(`cli.main`) `fsio.allow_dataless_download()`로 자기 프로세스의 정책을 켠다. hook·`sb-note`·`sb roots`·`sb install` 모두 해당한다.
- SessionStart는 dataless 원본도 그냥 읽는다. 내려받기를 기다리므로 3초 예산(`READ_BUDGET`)을 넘으면 시간 초과로 로컬 사본을 넣는다. EDEADLK(정책을 못 켬)면 사본을 넣고 경고를 한 줄 더한다.
- `PreToolUse`(matcher `Read`) hook이 brain 안 파일이면 Read 전에 내려받는다(8초 예산). 기록이 아니므로 수집이 꺼진 세션에서도 한다.
- `sb roots`가 검색 범위(`base/`, `important/`, `projects/`)의 dataless `.md`를 내려받은 뒤 범위를 출력한다(8초 예산). 다 못 받으면 stderr에 알린다.
- 실제 확인(2026-12-07, MacBook Pro): WORKS의 dataless 파일을 `head`로 읽으면 오류가 났고, `bin/sb hook pre-tool-use`를 한 번 돌린 뒤(약 1초) 같은 `head`로 읽혔다.
- 사용자 설정(Keep Downloaded, "항상 내 PC에 유지")은 필요 없다. 해도 해롭지 않다.

## dataless 판별

`os.stat(path).st_flags & 0x40000000` (`SF_DATALESS`, `<sys/stat.h>`). Python 3.9의 `stat` 모듈에는 이 상수가 없어 코드에 상수로 둔다. ~~dataless면 원본을 읽지 않고 바로 로컬 사본을 쓴다(읽으면 내려받을 때까지 막힌다).~~ D85부터 SessionStart는 판별하지 않고 읽는다. `sb.fetch`가 PreToolUse·`sb roots`에서 dataless인 것만 골라 내려받을 때 쓴다.
