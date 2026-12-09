# Slack 준비 (2b)

루틴이 보고·질문을 Slack으로 보내고, 봇이 보고 스레드의 답장과 버튼을 받으려면 사용자가 아래를 한 번 준비한다. 용도(개인·회사)마다 따로 한다. 2-0 계획서의 "2b 시작 전 사용자가 준비할 것"을 대신하는 실행 안내다.

기본은 **봇 DM**으로 보고를 받는다(결정 Q1). 채널로 받으려면 맨 아래 "채널로 받을 때"를 본다.

## 1. 워크스페이스와 앱

1. 개인용은 개인 Slack 워크스페이스(무료 플랜)를 만든다. 회사용은 회사 워크스페이스를 쓴다(관리자 승인이 필요할 수 있다).
2. <https://api.slack.com/apps> → **Create New App** → **From an app manifest** → 워크스페이스를 고르고 아래 JSON을 붙인다. 이름(`Second Brain`)은 바꿔도 된다. 회사용은 `Second Brain (회사)`처럼 나누면 헷갈리지 않는다.

```json
{
  "display_information": {
    "name": "Second Brain"
  },
  "features": {
    "app_home": {
      "home_tab_enabled": false,
      "messages_tab_enabled": true,
      "messages_tab_read_only_enabled": false
    },
    "bot_user": {
      "display_name": "Second Brain",
      "always_online": false
    }
  },
  "oauth_config": {
    "scopes": {
      "bot": [
        "chat:write",
        "files:write",
        "reactions:read",
        "reactions:write",
        "im:history",
        "im:write"
      ]
    }
  },
  "settings": {
    "event_subscriptions": {
      "bot_events": ["message.im"]
    },
    "interactivity": {
      "is_enabled": true
    },
    "org_deploy_enabled": false,
    "socket_mode_enabled": true,
    "token_rotation_enabled": false
  }
}
```

manifest가 정하는 것:
- Socket Mode를 켠다. Mac을 인터넷에 공개하지 않고 이벤트를 받는다(D31). Interactivity(버튼)도 켠다. Socket Mode에서는 Request URL이 필요 없다.
- App Home의 Messages 탭을 켜고 읽기 전용을 끈다. 그래야 봇 DM에 답장할 수 있다.
- bot scope: 보내기(`chat:write`), 보고 파일(`files:write`), 👀·✅ 반응(`reactions:*`), DM 열기·읽기(`im:*`).
- 이벤트: DM 메시지(`message.im`).

## 2. 토큰 두 개

1. **app-level 토큰**: 앱 설정 → **Basic Information** → **App-Level Tokens** → **Generate Token and Scopes**. scope는 `connections:write`, 이름은 아무거나. `xapp-…` 값을 복사한다.
2. **bot 토큰**: **Install App** → **Install to Workspace** → 허용. **Bot User OAuth Token**(`xoxb-…`)을 복사한다.
3. 내 Slack 사용자 ID: Slack에서 내 프로필 → **⋮** → **Copy member ID**(`U…`).

## 3. Keychain에 넣기 (기기마다)

같은 용도의 기기는 같은 토큰을 각자 Keychain에 넣는다(D86). 아래 명령은 값을 프롬프트로 받으므로 셸 기록에 남지 않는다. 개인용이면 `personal`, 회사용이면 `work`로 바꾼다.

```bash
security add-generic-password -U -a second-brain -s dev.second-brain.personal.slack-bot -w
security add-generic-password -U -a second-brain -s dev.second-brain.personal.slack-app -w
```

첫 줄에는 `xoxb-…`, 둘째 줄에는 `xapp-…`를 붙인다(각각 두 번 묻는다). 토큰을 바꿀 때도 같은 명령이다(`-U`가 덮어쓴다).

## 4. 설정과 설치

`~/.second-brain/config.json`의 `messenger`를 아래로 고친다(`U…`는 2-3의 내 ID).

```json
"messenger": {"type": "slack", "user": "U0123ABCD", "channel": null}
```

`U0123ABCD`는 예시다. 반드시 2-3에서 복사한 내 ID로 바꾼다(틀리면 봇이 내 답장을 남의 글로 보고 무시한다). `channel`은 봇 DM으로 받으면 `null` 그대로 둔다(채널로 받을 때만 아래 "채널로 받을 때" 참고).

그다음 저장소에서 설치 스크립트를 다시 실행한다. 설치본(`~/.second-brain/app`)을 main으로 갱신하고 `slack_sdk`를 pydeps에 받은 뒤 `sb install`을 부른다. messenger가 slack이면 봇 LaunchAgent(`dev.second-brain.<purpose>.bot`)가 올라간다. `sb install`만 따로 돌리면 인자가 필요하고(`--purpose`·`--device`·`--brain-root`), 설치본이 옛 코드면 Slack 모듈이 없어 봇이 동작하지 않는다.

```bash
cd <second-brain 저장소>
scripts/install-app.sh -- --purpose personal --device <기기 이름> --brain-root "<brain 경로>"
```

`--device`와 `--brain-root`는 `~/.second-brain/config.json`의 `device`·`brain_root`와 같은 값을 쓴다. 이 명령은 2a 추출 등 main의 다른 새 기능도 함께 깐다.

## 5. 확인

```bash
sb bot doctor
```

모든 줄이 `OK`면 끝이다. 줄마다 뜻:
- `설정`, `토큰`: config와 Keychain.
- `bot 토큰`: 봇 사용자와 빠진 scope. 빠졌으면 manifest를 고치고 앱을 다시 설치한 뒤 새 bot 토큰을 Keychain에 넣는다.
- `보낼 곳`: DM 채널 ID.
- `app 토큰`: Socket Mode 연결 주소를 받는지.
- `slack_sdk`: `~/.second-brain/pydeps`의 버전(3.48.0). 없으면 `scripts/install-app.sh`를 다시 실행한다.
- `LaunchAgent`: 봇이 올라가 있는지.
- `접근`: 봇이 2시간 안에 드라이브 업로드를 확인했는지. 봇은 이것이 확인될 때만 Slack에 연결한다(D86, 결정 Q2). 설치 직후에는 probe가 올라갈 때까지(15분–1시간) `FAIL`일 수 있다.

봇 로그는 `~/.second-brain/logs/bot-<날짜>.log`, launchd 출력은 `bot-launchd.log`다.

## 쓰는 법

- 매일 보고 메시지의 **스레드**에 답장한다. 예: `3번 제외. 이미 아는 내용 / 5번 제외`.
- 봇이 👀를 달고, 반영하면 ✅를 단 뒤 무엇을 제외했는지 되짚어 답한다.
- 잘못 알아들었으면 같은 스레드에 `되돌려`(바로 앞 답장의 제외를 되돌림) 또는 `3번 되돌려`라고 답한다.
- 👀가 달렸다가 ✅ 없이 사라지면 지금 반영할 수 없는 상태다. 드라이브 접근 확인 전이거나 다른 기기가 정리 중이면 봇이 연결돼 있는 동안 5분 안에 다시 시도한다. 해석(LLM) 실패나 다시 해도 같은 오류는 다음 날 루틴이 처리한다. 👀만 오래 남아 있으면 봇이 처리 중에 멈춘 것이고, 다음 루틴이 처리한다.
- 봇은 답장을 해석하는 동안(LLM, 길면 3분쯤) 저장소 lock을 쥔다. 그 사이 같은 기기에서 `sb install`을 하면 루틴·봇 중지를 미루고 경고하고, 다른 기기에서 누른 버튼 답은 "다른 기기가 정리 중" 안내를 받을 수 있다. 잠시 뒤 다시 하면 된다.
- "DM에도 보내기"를 켜고 단 답장도 같게 처리한다. 답장을 고치거나 지운 것은 다시 처리하지 않는다.
- 버튼 질문은 누르면 메시지가 답으로 바뀐다. 봇이 연결돼 있지 않을 때 누르면 Slack이 오류를 보여 준다. 다음 날 질문이 다시 온다.

## 채널로 받을 때

1. manifest의 bot scope에서 `im:history`, `im:write`를 빼고, 공개 채널이면 `channels:history`, 비공개 채널이면 `groups:history`를 넣는다. `bot_events`는 `message.channels` 또는 `message.groups`로 바꾼다.
2. 채널에서 `/invite @Second Brain`으로 봇을 초대한다.
3. 채널 ID(채널 이름 → 맨 아래 `C…`/`G…`)를 `messenger.channel`에 넣는다.
