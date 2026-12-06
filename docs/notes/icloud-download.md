# iCloud 내려받기 요청 방법 확인 (D83 §3)

2026-12-05, MacBook Air · user, macOS 26.2 (25C56).

## brctl download: 이 기기에 없음

부작용 없는 도움말로만 확인했다.

- `which brctl` → `/usr/bin/brctl`
- `brctl help`의 명령 목록: `diagnose`, `log`, `dump`, `status`, `accounts`, `quota`, `monitor`, `spotlight`. **`download`(와 `evict`)가 없다.** 예전 macOS에 있던 `brctl download <경로>`는 이 버전에서 쓸 수 없다.
- `fileproviderctl` 도움말에도 내려받기(materialize, download) 명령이 없다.

## 내려받기 요청은 하지 않는다 (D84, 2026-12-06)

처음(결정 B, 2026-12-05)에는 SessionStart가 원본을 못 읽으면 떼어 낸 python 프로세스가 그 파일을 한 번 읽어 내려받게 했다 (`src/sb/prefetch.py`). 실제 기기에서 이것이 작동하지 않아 없앴다.

2026-12-06, MacBook Air · user에서 확인한 것:
- Mac mini가 쓴 수집함 파일(dataless, `st_flags` 0x40000060)을 Claude Code가 띄운 프로세스(Bash 도구, 샌드박스 끔 포함)에서 읽으면 곧바로 `OSError(11, 'Resource deadlock avoided')`가 난다. 기다려도 내려받지 않는다.
- 같은 파일을 일반 터미널에서 `head`로 읽으면 내려받아지고 내용이 나온다.
- hook도 Claude Code가 띄우므로, hook에서 떼어 낸 프로세스도 같은 제한을 받는다고 본다. 그래서 그 내려받기 요청은 아무 일도 하지 않았다.

지금 방식:
- 최신본 보장은 brain 폴더의 Finder "다운로드 상태 유지(Keep Downloaded)" 설정이 맡는다. 설치기가 끝에 확인해 경고한다.
- SessionStart는 원본이 dataless면 로컬 사본을 넣고, `systemMessage`에 Keep Downloaded 설정 경고를 한 줄 더한다. 시간 초과·읽기 오류에는 이 경고를 붙이지 않는다 (원인이 다를 수 있다).
- Claude Code 밖에서 내려받는 LaunchAgent는 기기마다 백그라운드 작업이 늘어 만들지 않았다. Keep Downloaded가 켜져 있으면 필요 없다.

## dataless 판별

`os.stat(path).st_flags & 0x40000000` (`SF_DATALESS`, `<sys/stat.h>`). Python 3.9의 `stat` 모듈에는 이 상수가 없어 코드에 상수로 둔다. dataless면 원본을 읽지 않고 바로 로컬 사본을 쓴다(읽으면 내려받을 때까지 막힌다).
