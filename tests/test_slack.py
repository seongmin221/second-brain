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

def test_call_json_and_auth_header():
    op = Opener(_Resp({"ok": True, "ts": "1.2"}))
    api = SlackApi(TOKEN, opener=op)
    assert api.call("chat.postMessage", channel="C1", text="안녕", thread_ts=None)["ts"] == "1.2"
    req = op.requests[0]
    assert req.full_url == "https://slack.com/api/chat.postMessage"
    assert req.get_header("Authorization") == f"Bearer {TOKEN}"
    assert req.get_header("Content-type").startswith("application/json")
    assert json.loads(req.data.decode()) == {"channel": "C1", "text": "안녕"}  # None은 빼고 보낸다


def test_call_form_encoding():
    op = Opener(_Resp({"ok": True}))
    SlackApi(TOKEN, opener=op).call("files.completeUploadExternal", form=True,
                                    files=[{"id": "F1", "title": "a.md"}], channel_id="C1")
    req = op.requests[0]
    assert req.get_header("Content-type") == "application/x-www-form-urlencoded"
    form = dict(urllib.parse.parse_qsl(req.data.decode()))
    assert json.loads(form["files"]) == [{"id": "F1", "title": "a.md"}] and form["channel_id"] == "C1"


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


def test_upload_posts_bytes_without_token():
    op = Opener(_Resp({}, status=200))
    SlackApi(TOKEN, opener=op).upload("https://files.example/u", b"abc")
    req = op.requests[0]
    assert req.data == b"abc" and req.get_header("Authorization") is None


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
        SlackMessenger(_cfg(tmp_path, {"type": "slack"}), api=FakeSlack())


def test_send_text_dm_opens_once(tmp_path):
    fake = FakeSlack()
    m = SlackMessenger(_cfg(tmp_path, {"type": "slack", "user": "UME", "channel": None}), api=fake)
    r1, r2 = m.send_text("하나"), m.send_text("둘")
    assert fake.methods() == ["conversations.open", "chat.postMessage", "chat.postMessage"]
    assert fake.calls[0][1] == {"users": "UME"}
    assert [c[1]["channel"] for c in fake.calls[1:]] == [DM, DM]
    assert r1 == fake.messages[DM][0]["ts"] and r1 != r2


def test_send_text_configured_channel_and_thread(tmp_path):
    fake = FakeSlack()
    m = SlackMessenger(_cfg(tmp_path, {"type": "slack", "user": "UME", "channel": "C9"}), api=fake)
    parent = m.send_text("보고")
    m.send_text("답", thread=parent)
    assert "conversations.open" not in fake.methods()
    assert fake.calls[-1][1]["thread_ts"] == parent and fake.calls[-1][1]["channel"] == "C9"


def test_send_file_three_steps(tmp_path):
    fake = FakeSlack()
    m = SlackMessenger(_cfg(tmp_path, {"type": "slack", "user": "UME"}), api=fake)
    path = tmp_path / "2026-12-07.md"
    path.write_text("# 보고\n", encoding="utf-8")
    ref = m.send_file(path, thread="1001.000100")
    assert [c for c in fake.methods() if c != "conversations.open"] == [
        "files.getUploadURLExternal", "upload", "files.completeUploadExternal"]
    assert fake.calls[1][1] == {"filename": "2026-12-07.md", "length": len("# 보고\n".encode())}
    assert ref == "file:F1" and fake.files["F1"]["thread_ts"] == "1001.000100" and fake.files["F1"]["channel"] == DM
    assert fake.uploads[0][1] == "# 보고\n".encode()


def test_send_file_missing(tmp_path):
    m = SlackMessenger(_cfg(tmp_path, {"type": "slack", "user": "UME"}), api=FakeSlack())
    with pytest.raises(MessengerError):
        m.send_file(tmp_path / "없음.md")


def _q():
    return Question("demote-20261207-ab12", "demote", "X를 내릴까요?", (("yes", "내림"), ("no", "그대로")), {})


def test_ask_blocks(tmp_path):
    fake = FakeSlack()
    m = SlackMessenger(_cfg(tmp_path, {"type": "slack", "user": "UME"}), api=fake)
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
