# NAVER WORKS 준비 (회사용)

회사용 brain(`purpose: work`)의 보고·질문·답장을 Works 채널로 주고받으려면 사용자가 아래를 한 번 준비한다. 설계는 `docs/superpowers/specs/2026-12-16-works-messenger-design.md`, 구현 계획은 `docs/plans/2026-12-16-works-messenger.md`다.

이 저장소는 개인 저장소다. 토큰, 채널 ID, 사용자 ID, 사내 API 주소는 여기에 적지 않고 기기의 `~/.second-brain/config.json`과 Keychain에만 둔다.

## 1. 채널과 보내는 계정

1. Works에 비공개 채널 `sb-보고`를 만든다. 멤버는 나와 보내는 계정(공용 별도 계정)이다.
2. 보내는 계정으로 로그인해 PAT를 발급한다. scope는 `message`, 만료는 최대 180일이다.
   - 그 계정의 비밀번호가 바뀌면 그 계정의 PAT가 모두 만료된다. 공용 계정이면 다른 사람이 바꿔도 끊긴다. 끊기면 세션 시작 경고와 `sb bot doctor`에 나온다.

## 2. 토큰 넣기 (회사용 Mac마다)

PAT는 400–500자다. `security … -w`처럼 입력창으로 넣으면 128자에서 잘리므로, 값을 인자로 넘긴다. Claude Code 안에서는 앞에 `!`를 붙여 직접 실행한다(값은 채팅에 내지 않는다).

```
! read -rs T && security add-generic-password -U -a second-brain -s dev.second-brain.work.works-msg -w "$T"; unset T
```

## 3. 설정 채우기

`~/.second-brain/config.json`의 `messenger`를 아래 모양으로 채운다. 값은 자리표시다.

```json
{"type": "works", "base": "<API 주소>", "channel": "<sb-보고 채널 ID>", "user": "<내 Works ID>", "sender": "<보내는 계정 Works ID>"}
```

- `base`, `channel`부터 넣고 `sb works members`를 실행하면 참여자 ID와 표시 이름이 나온다. 그것으로 `user`, `sender`를 채운다.
- `user`와 `sender`가 같으면 설정 오류다.

## 4. 설치와 확인

1. `scripts/install-app.sh`를 다시 실행한다. 메신저가 works면 상주 봇 LaunchAgent(`dev.second-brain.work.bot`)가 올라간다.
2. `sb bot doctor`를 실행해 모든 줄이 `OK`인지 본다. 이 명령은 보내지 않는다. 확인하는 것:
   - 설정 다섯 칸
   - 토큰(길이만, 400자 미만이면 잘렸을 수 있음)
   - 참여자 목록과 멤버
   - LaunchAgent
   - 드라이브 접근
   - 고장 기록
3. **실제로 보내 보기는 매번 사용자가 승인한 뒤에** 한다: `sb works send-test --yes`. 시험 글 한 건과 멘션 알림이 오는지 본다.
4. 다음 루틴의 보고 스레드에 `1번 제외` 같은 답장을 달아, 30초 안에 `처리 중 · <기기> · <번호>`와 `반영함 · <번호>`가 붙는지 본다.

## 동작 요약

- 루틴은 보고 요약을 채널 글로(멘션) 보내고, 본문을 그 스레드에 글로 나눠(멘션 없음) 단다. 질문은 채널 최상위 글로 번호 선택지와 함께 보내고, 답이 없으면 다음 날부터 같은 질문 스레드에 `아직 답 없음`을 단다.
- 회사용 Mac마다 상주 봇이 드라이브 접근이 확인되는 동안 30초마다 한 바퀴 읽는다. 한 바퀴에 최대 4번(최상위 1번 + 스레드 3번) 부른다. 회사 공용 한도(분당 200)를 아끼려는 것이다.
- 두 기기가 같은 답장을 보면 처리 표시가 먼저 붙은 기기가 처리한다. 완료 줄 없이 10분이 지난 표시는 무효로 보고 다른 기기가 이어받는다.
- Works가 안 될 때(401·403, 토큰 없음, 다른 계정 토큰)는 메신저로 알릴 수 없으므로, 세션 시작 경고 한 줄과 `sb bot doctor`, 봇 로그(`~/.second-brain/logs/bot-<날짜>.log`)에 남긴다. 고친 뒤 첫 성공 호출에서 경고가 사라진다.
