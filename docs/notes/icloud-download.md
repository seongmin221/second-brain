# iCloud 내려받기 요청 방법 확인 (D83 §3)

2026-12-05, MacBook Air · user, macOS 26.2 (25C56).

## brctl download: 이 기기에 없음

부작용 없는 도움말로만 확인했다.

- `which brctl` → `/usr/bin/brctl`
- `brctl help`의 명령 목록: `diagnose`, `log`, `dump`, `status`, `accounts`, `quota`, `monitor`, `spotlight`. **`download`(와 `evict`)가 없다.** 예전 macOS에 있던 `brctl download <경로>`는 이 버전에서 쓸 수 없다.
- `fileproviderctl` 도움말에도 내려받기(materialize, download) 명령이 없다.

## 고른 방법 (결정 B, 2026-12-05 사용자 결정)

내려받지 않은(dataless) 파일은 읽으면 iCloud가 내려받는다. 그래서 SessionStart가 원본을 못 읽었을 때(내려받지 않음 또는 3초 초과) 떼어 낸 python 프로세스가 그 파일을 한 번 끝까지 읽는다 (`src/sb/prefetch.py`).

- brctl 확인은 하지 않는다 (이 기기에 없음).
- iCloud 경로(`~/Library/Mobile Documents/` 아래)만. WORKS는 건너뛴다.
- `start_new_session=True`, 입출력 DEVNULL, 기다리지 않는다.
- 떼어 낸 프로세스는 스스로 10분(`MAX_SECONDS = 600`) 상한을 두고 넘으면 끝낸다. macOS에는 `timeout` 명령이 없다.
- 같은 파일에 이미 돌고 있으면 또 띄우지 않는다. 잠금 파일은 `~/.second-brain/cache/prefetch/<경로 sha1>.lock`이고 안에 자식 pid를 적는다. pid가 죽었거나 잠금이 상한+1분보다 오래됐으면 새로 띄운다.

## dataless 판별

`os.stat(path).st_flags & 0x40000000` (`SF_DATALESS`, `<sys/stat.h>`). Python 3.9의 `stat` 모듈에는 이 상수가 없어 코드에 상수로 둔다. dataless면 원본을 읽지 않고 바로 로컬 사본을 쓴다(읽으면 내려받을 때까지 막힌다).
