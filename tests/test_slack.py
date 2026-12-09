from __future__ import annotations

import io
import json
import sys
import urllib.error
import urllib.parse
from types import SimpleNamespace

import pytest

from fake_slack import DM, FakeSlack
from sb.config import Config
from sb.messenger import MessengerError, Question, get_messenger
from sb.messenger.slack import (SlackApi, SlackError, SlackMessenger, app_service, bot_service, parse_action,
                                question_blocks, read_token)

TOKEN = "xoxb-secret-123"


class _Resp:
    def __init__(self, body: dict, headers=None, status=200):
        self._body = json.dumps(body).encode()
        self.headers = headers or {}
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Opener:
    """urlopen 대역. 받은 Request를 남기고, 차례로 정한 응답(또는 예외)을 낸다."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _http_error(code, headers=None):
    return urllib.error.HTTPError("https://slack.com/api/x", code, "err", headers or {}, io.BytesIO(b""))


def _cfg(tmp_path, messenger=None):
    return Config("personal", "mac-mini-seongmin", tmp_path / "brain", messenger)


# ---- SlackApi ----

def test_call_form_and_auth_header():
    op = Opener(_Resp({"ok": True, "ts": "1.2"}))
    api = SlackApi(TOKEN, opener=op)
    assert api.call("chat.postMessage", channel="C1", text="안녕", thread_ts=None)["ts"] == "1.2"
    req = op.requests[0]
    assert req.full_url == "https://slack.com/api/chat.postMessage"
    assert req.get_header("Authorization") == f"Bearer {TOKEN}"
    assert req.get_header("Content-type") == "application/x-www-form-urlencoded"
    assert dict(urllib.parse.parse_qsl(req.data.decode())) == {"channel": "C1", "text": "안녕"}  # None은 빼고 보낸다


def test_call_form_json_values():
    op = Opener(_Resp({"ok": True}))
    SlackApi(TOKEN, opener=op).call("files.completeUploadExternal",
                                    files=[{"id": "F1", "title": "a.md"}], channel_id="C1")
    req = op.requests[0]
    assert req.get_header("Content-type") == "application/x-www-form-urlencoded"
    form = dict(urllib.parse.parse_qsl(req.data.decode()))
    assert json.loads(form["files"]) == [{"id": "F1", "title": "a.md"}] and form["channel_id"] == "C1"


# 리뷰 1-1·2: 쓰는 모든 메서드 × 보내는 형식. 가짜 Slack은 읽기·파일 메서드에 JSON 본문이 오면 실제처럼 실패한다.
# SlackApi는 모든 메서드를 form으로 보내므로 어느 메서드도 이 규칙에 걸리지 않는다.
USED_METHODS = [
    ("auth.test", {}),
    ("apps.connections.open", {}),
    ("conversations.open", {"users": "UME"}),
    ("chat.postMessage", {"channel": DM, "text": "x", "blocks": [{"type": "section"}]}),
    ("chat.update", {"channel": DM, "ts": "<ts>", "text": "y", "blocks": []}),
    ("reactions.add", {"channel": DM, "timestamp": "<ts>", "name": "eyes"}),
    ("reactions.remove", {"channel": DM, "timestamp": "<ts>", "name": "white_check_mark"}),
    ("conversations.replies", {"channel": DM, "ts": "<ts>", "limit": 200}),
    ("files.getUploadURLExternal", {"filename": "a.md", "length": 3}),
    ("files.completeUploadExternal", {"files": [{"id": "F1", "title": "a.md"}], "channel_id": DM}),
]


@pytest.mark.parametrize("method,params", USED_METHODS, ids=[m for m, _ in USED_METHODS])
def test_every_used_method_is_accepted(method, params):
    fake = FakeSlack()
    ts = fake.post(DM, "보고")
    fake.files["F1"] = {"filename": "a.md", "length": 3}
    fake.find(DM, ts)["reactions"] = [{"name": "white_check_mark", "users": ["UBOT"], "count": 1}]
    params = {k: (ts if v == "<ts>" else v) for k, v in params.items()}
    assert fake.api.call(method, **params)["ok"] is True
    assert fake.calls[-1] == (method, params)


@pytest.mark.parametrize("method", ["auth.test", "conversations.replies", "files.getUploadURLExternal",
                                    "files.completeUploadExternal"])
def test_fake_rejects_json_body_like_slack(method):
    """가짜 Slack이 규칙을 검사하는지: 같은 메서드를 JSON 본문으로 보내면 실패한다."""
    import urllib.request
    fake = FakeSlack()
    req = urllib.request.Request("https://slack.com/api/" + method, data=b"{}", method="POST",
                                 headers={"Authorization": "Bearer x", "Content-Type": "application/json"})
    with fake.http(req) as resp:
        assert json.loads(resp.read())["error"] == "invalid_arguments"


def test_fake_requires_token():
    import urllib.request
    req = urllib.request.Request("https://slack.com/api/auth.test", data=b"", method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with FakeSlack().http(req) as resp:
        assert json.loads(resp.read())["error"] == "not_authed"


def test_call_slack_error_has_no_token():
    api = SlackApi(TOKEN, opener=Opener(_Resp({"ok": False, "error": "channel_not_found"})))
    with pytest.raises(SlackError) as ei:
        api.call("chat.postMessage", channel="C1", text="x")
    assert ei.value.error == "channel_not_found" and ei.value.method == "chat.postMessage"
    assert TOKEN not in str(ei.value) and TOKEN not in repr(api)


def test_ratelimit_retry_once():
    slept = []
    op = Opener(_http_error(429, {"Retry-After": "2"}), _Resp({"ok": True, "ts": "9"}))
    assert SlackApi(TOKEN, opener=op, sleep=slept.append).call("chat.postMessage")["ts"] == "9"
    assert slept == [2.0]
    op = Opener(_http_error(429, {"Retry-After": "2"}), _http_error(429, {"Retry-After": "2"}))
    with pytest.raises(SlackError) as ei:
        SlackApi(TOKEN, opener=op, sleep=lambda s: None).call("chat.postMessage")
    assert ei.value.error == "ratelimited"


def test_ratelimit_too_long():
    slept = []
    op = Opener(_http_error(429, {"Retry-After": "120"}))
    with pytest.raises(SlackError) as ei:
        SlackApi(TOKEN, opener=op, sleep=slept.append).call("chat.postMessage")
    assert ei.value.error == "ratelimited" and slept == []


def test_http_error():
    with pytest.raises(SlackError) as ei:
        SlackApi(TOKEN, opener=Opener(_http_error(500))).call("chat.postMessage")
    assert ei.value.error == "http-500"


def test_network_error():
    with pytest.raises(MessengerError) as ei:
        SlackApi(TOKEN, opener=Opener(urllib.error.URLError("down"))).call("chat.postMessage")
    assert isinstance(ei.value, SlackError) and ei.value.error == "network"
    with pytest.raises(SlackError):
        SlackApi(TOKEN, opener=Opener(TimeoutError("slow"))).call("chat.postMessage")


def test_scopes_from_header():
    op = Opener(_Resp({"ok": True, "user_id": "UBOT"}, headers={"x-oauth-scopes": "chat:write, im:history"}))
    assert SlackApi(TOKEN, opener=op).scopes() == {"chat:write", "im:history"}


class _TextResp(_Resp):
    def __init__(self, text: str):
        super().__init__({})
        self._body = text.encode()


def test_upload_accepts_text_reply_without_token():
    """리뷰 1-1: 업로드 주소는 JSON이 아니라 "OK - 3" 같은 글로 답한다. HTTP 2xx면 성공이다."""
    op = Opener(_TextResp("OK - 3"))
    SlackApi(TOKEN, opener=op).upload("https://files.example/u", b"abc")
    req = op.requests[0]
    assert req.data == b"abc" and req.get_header("Authorization") is None


def test_upload_http_error():
    with pytest.raises(SlackError) as e:
        SlackApi(TOKEN, opener=Opener(_http_error(500))).upload("https://files.example/u", b"abc")
    assert e.value.error == "http-500"


# ---- 토큰 ----

def test_service_names():
    assert bot_service("personal") == "dev.second-brain.personal.slack-bot"
    assert app_service("work") == "dev.second-brain.work.slack-app"


def test_read_token_keychain():
    seen = []

    def run(argv, **kw):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout="xoxb-1\n", stderr="")
    assert read_token(bot_service("personal"), run=run) == "xoxb-1"
    assert seen[0] == ["/usr/bin/security", "find-generic-password", "-a", "second-brain",
                       "-s", "dev.second-brain.personal.slack-bot", "-w"]


def test_read_token_missing():
    def run(argv, **kw):
        return SimpleNamespace(returncode=44, stdout="", stderr="could not be found")
    with pytest.raises(SlackError) as ei:
        read_token("dev.second-brain.personal.slack-bot", run=run)
    assert ei.value.error == "no-token" and "dev.second-brain.personal.slack-bot" in str(ei.value)

    def boom(argv, **kw):
        raise OSError("no security")
    with pytest.raises(SlackError):
        read_token("x", run=boom)


# ---- SlackMessenger ----

def test_messenger_requires_user(tmp_path):
    with pytest.raises(MessengerError):
        SlackMessenger(_cfg(tmp_path, {"type": "slack"}), api=FakeSlack().api)


def test_send_text_dm_opens_once(tmp_path):
    fake = FakeSlack()
    m = SlackMessenger(_cfg(tmp_path, {"type": "slack", "user": "UME", "channel": None}), api=fake.api)
    r1, r2 = m.send_text("하나"), m.send_text("둘")
    assert fake.methods() == ["conversations.open", "chat.postMessage", "chat.postMessage"]
    assert fake.calls[0][1] == {"users": "UME"}
    assert [c[1]["channel"] for c in fake.calls[1:]] == [DM, DM]
    assert r1 == fake.messages[DM][0]["ts"] and r1 != r2


def test_send_text_configured_channel_and_thread(tmp_path):
    fake = FakeSlack()
    m = SlackMessenger(_cfg(tmp_path, {"type": "slack", "user": "UME", "channel": "C9"}), api=fake.api)
    parent = m.send_text("보고")
    m.send_text("답", thread=parent)
    assert "conversations.open" not in fake.methods()
    assert fake.calls[-1][1]["thread_ts"] == parent and fake.calls[-1][1]["channel"] == "C9"


def test_send_file_three_steps(tmp_path):
    fake = FakeSlack()
    m = SlackMessenger(_cfg(tmp_path, {"type": "slack", "user": "UME"}), api=fake.api)
    path = tmp_path / "2026-12-07.md"
    path.write_text("# 보고\n", encoding="utf-8")
    ref = m.send_file(path, thread="1001.000100")
    assert [c for c in fake.methods() if c != "conversations.open"] == [
        "files.getUploadURLExternal", "upload", "files.completeUploadExternal"]
    assert fake.calls[1][1] == {"filename": "2026-12-07.md", "length": len("# 보고\n".encode())}
    assert ref == "file:F1" and fake.files["F1"]["thread_ts"] == "1001.000100" and fake.files["F1"]["channel"] == DM
    assert fake.uploads[0][1] == "# 보고\n".encode()


def test_send_file_missing(tmp_path):
    m = SlackMessenger(_cfg(tmp_path, {"type": "slack", "user": "UME"}), api=FakeSlack().api)
    with pytest.raises(MessengerError):
        m.send_file(tmp_path / "없음.md")


def _q():
    return Question("demote-20261207-ab12", "demote", "X를 내릴까요?", (("yes", "내림"), ("no", "그대로")), {})


def test_ask_blocks(tmp_path):
    fake = FakeSlack()
    m = SlackMessenger(_cfg(tmp_path, {"type": "slack", "user": "UME"}), api=fake.api)
    ref = m.ask(_q(), thread="1001.000100")
    params = fake.calls[-1][1]
    assert params["text"] == "X를 내릴까요?" and params["thread_ts"] == "1001.000100"
    actions = params["blocks"][1]
    assert actions["block_id"] == "sbq:demote-20261207-ab12"
    assert [(b["value"], b["text"]["text"]) for b in actions["elements"]] == [("yes", "내림"), ("no", "그대로")]
    assert len({b["action_id"] for b in actions["elements"]}) == 2
    assert ref == fake.messages[DM][-1]["ts"]


def test_parse_action():
    blocks = question_blocks(_q())
    payload = {"type": "block_actions", "user": {"id": "UME"},
               "actions": [{"block_id": blocks[1]["block_id"], "action_id": "sbq-0", "value": "yes"}]}
    assert parse_action(payload) == ("demote-20261207-ab12", "yes")
    assert parse_action({"type": "block_actions", "actions": [{"block_id": "other", "value": "x"}]}) is None
    assert parse_action({"type": "view_submission"}) is None
    assert parse_action({"type": "block_actions", "actions": []}) is None


def test_get_messenger_slack(tmp_path, monkeypatch):
    import sb.messenger.slack as slack
    monkeypatch.setattr(slack, "read_token", lambda service, run=None: "xoxb-t")
    m = get_messenger(_cfg(tmp_path, {"type": "slack", "user": "UME"}))
    assert isinstance(m, SlackMessenger)


def test_get_messenger_slack_no_token(tmp_path, monkeypatch):
    import sb.messenger.slack as slack

    def missing(service, run=None):
        raise SlackError("keychain", "no-token")
    monkeypatch.setattr(slack, "read_token", missing)
    with pytest.raises(MessengerError):
        get_messenger(_cfg(tmp_path, {"type": "slack", "user": "UME"}))


def test_module_has_no_slack_sdk():
    import sb.messenger.slack  # noqa: F401
    assert not any(name == "slack_sdk" or name.startswith("slack_sdk.") for name in sys.modules)
