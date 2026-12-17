from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from fake_works import FakeWorks
from sb.config import Config
from sb.messenger.works_api import (WorksApi, WorksError, clear_fault, fault_warning, read_fault, read_token,
                                    record_fault, works_service)

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 16, 10, 0, tzinfo=KST)


@pytest.fixture
def fake():
    return FakeWorks()


@pytest.fixture
def cfg(tmp_path):
    return Config("work", "mac-mini-user", tmp_path / "brain", None)


@pytest.fixture
def sb_home(tmp_path):
    return tmp_path / "sbhome"


def test_list_pages_and_post_reply(fake):
    p = fake.says("원글", sender="USB")
    fake.says("둘째")
    r = fake.api.reply("CH", int(p["messageId"]), "답")
    assert r["channelId"] == fake.thread_room_of(int(p["messageId"]))
    msgs, nxt = fake.api.list("CH", base_sec=0, count=1)
    assert len(msgs) == 1 and msgs[0]["threadChannelId"] == r["channelId"] and nxt is not None
    rest, nxt = fake.api.list("CH", cursor=nxt, count=1)
    assert [m["content"] for m in rest] == ["둘째"] and nxt is None


def test_rate_window_reserves_for_send(fake):
    for _ in range(18):
        fake.api.list("CH", base_sec=0, wait=False)
    with pytest.raises(WorksError) as e:
        fake.api.list("CH", base_sec=0, wait=False)  # 20 - 2 = 18까지
    assert e.value.kind == "budget" and e.value.transient
    t0 = fake.now()
    fake.api.post("CH", "보내기는 남은 2회를 쓴다")
    assert fake.now() == t0  # 기다리지 않았다


def test_waiting_read_sleeps_until_window_frees(fake):
    for _ in range(18):
        fake.api.list("CH", base_sec=0)
    t0 = fake.now()
    fake.api.list("CH", base_sec=0)
    assert fake.now() - t0 >= 59


def test_429_pauses_then_retries(fake):
    fake.next_status("list", 429, {"Retry-After": "3", "ratelimit-reset": "5"})
    t0 = fake.now()
    fake.api.list("CH", base_sec=0)
    assert fake.now() - t0 >= 5  # max(Retry-After, reset, 1)
    assert fake.ops() == ["list", "list"]


def test_429_without_wait_is_transient(fake):
    fake.next_status("list", 429, {"Retry-After": "3"})
    with pytest.raises(WorksError) as e:
        fake.api.list("CH", base_sec=0, wait=False)
    assert e.value.kind == "ratelimited" and e.value.transient
    with pytest.raises(WorksError) as e:  # 멈춘 동안은 부르지 않는다
        fake.api.list("CH", base_sec=0, wait=False)
    assert e.value.kind == "budget" and fake.ops() == ["list"]


def test_post_maybe_on_drop_and_5xx(fake):
    fake.drop_after_create("post")
    with pytest.raises(WorksError) as e:
        fake.api.post("CH", "x")
    assert (e.value.sent, e.value.kind) == ("maybe", "network")
    fake.next_status("post", 503)
    with pytest.raises(WorksError) as e:
        fake.api.post("CH", "x")
    assert (e.value.sent, e.value.kind) == ("maybe", "server")
    fake.next_status("list", 500)
    with pytest.raises(WorksError) as e:
        fake.api.list("CH", base_sec=0)
    assert e.value.sent == "no"


@pytest.mark.parametrize("status,kind", [(400, "rejected"), (403, "scope"), (404, "gone"), (410, "gone")])
def test_error_kinds(fake, status, kind):
    fake.next_status("post", status)
    with pytest.raises(WorksError) as e:
        fake.api.post("CH", "x")
    assert (e.value.kind, e.value.sent, e.value.transient) == (kind, "no", False)


def test_401_rereads_token_once(fake):
    tokens = iter(["old", "pat-fake"])
    api = WorksApi(fake.base, lambda: next(tokens), opener=fake.http, clock=fake.now, sleep=fake.advance)
    api.list("CH", base_sec=0)  # 첫 401 뒤 다시 읽어 성공
    bad = WorksApi(fake.base, lambda: "bad", opener=fake.http, clock=fake.now, sleep=fake.advance)
    with pytest.raises(WorksError) as e:
        bad.list("CH", base_sec=0)
    assert e.value.kind == "auth" and e.value.fault


def test_redirect_is_error(fake):
    fake.next_status("list", 302, {"Location": "https://elsewhere.invalid/"})
    with pytest.raises(WorksError) as e:
        fake.api.list("CH", base_sec=0)
    assert e.value.kind == "rejected"


def test_default_opener_does_not_follow_redirects():
    import urllib.request
    api = WorksApi("https://works.example.invalid/v1.0/", lambda: "t")
    handlers = [type(h).__name__ for h in api._opener.__self__.handlers]  # type: ignore[attr-defined]
    assert "HTTPRedirectHandler" not in handlers
    assert any(isinstance(h, urllib.request.HTTPRedirectHandler) for h in api._opener.__self__.handlers)


def test_fault_recorded_and_cleared(fake, cfg, sb_home):
    def hook(e):
        return record_fault(cfg, e, NOW, sb_home) if e else clear_fault(cfg, sb_home)
    api = WorksApi(fake.base, lambda: "bad", opener=fake.http, clock=fake.now, sleep=fake.advance, on_fault=hook)
    with pytest.raises(WorksError):
        api.list("CH", base_sec=0)
    assert read_fault(cfg, sb_home)["kind"] == "auth"
    assert "Works 메신저가 끊겼습니다(auth, 12/16부터)" in fault_warning(cfg, sb_home)
    good = WorksApi(fake.base, lambda: "pat-fake", opener=fake.http, clock=fake.now, sleep=fake.advance,
                    on_fault=hook)
    good.list("CH", base_sec=0)
    assert read_fault(cfg, sb_home) is None and fault_warning(cfg, sb_home) is None


def test_fault_keeps_first_seen(cfg, sb_home):
    e = WorksError("list", "auth", 401, "no")
    record_fault(cfg, e, NOW, sb_home)
    record_fault(cfg, e, NOW + timedelta(days=1), sb_home)
    f = read_fault(cfg, sb_home)
    assert f["first"] == NOW.isoformat() and f["last"] == (NOW + timedelta(days=1)).isoformat()


def test_transient_errors_do_not_clear_or_record(fake, cfg, sb_home):
    seen = []
    api = WorksApi(fake.base, lambda: "pat-fake", opener=fake.http, clock=fake.now, sleep=fake.advance,
                   on_fault=seen.append)
    fake.next_status("list", 500)
    with pytest.raises(WorksError):
        api.list("CH", base_sec=0)
    assert seen == []


def test_error_text_has_no_secrets(fake):
    fake.next_status("post", 400)
    with pytest.raises(WorksError) as e:
        fake.api.post("CH", "비밀 본문")
    assert "비밀 본문" not in str(e.value) and "pat-fake" not in str(e.value) and "CH" not in str(e.value)
    assert "pat-fake" not in repr(fake.api)


def test_members_and_token(fake):
    assert [m["userId"] for m in fake.api.members("CH")] == ["UME", "USB"]
    assert works_service("work") == "dev.second-brain.work.works-msg"

    class P:
        returncode, stdout = 44, ""
    with pytest.raises(WorksError) as e:
        read_token("svc", run=lambda *a, **k: P())
    assert e.value.kind == "no-token" and e.value.fault


def test_window_count_is_thread_safe(fake, monkeypatch):
    import threading
    api = fake.api
    real_used = api._used

    def slow_used(now):  # 셈과 기록 사이에 다른 스레드가 끼어들 틈을 만든다
        n = real_used(now)
        threading.Event().wait(0.001)
        return n
    monkeypatch.setattr(api, "_used", slow_used)
    ok, bad = [], []

    def call():
        try:
            api._slot("list", False, False)
            ok.append(1)
        except WorksError:
            bad.append(1)
    ts = [threading.Thread(target=call) for _ in range(30)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(ok) == 18 and len(bad) == 12


def test_fault_backs_off_instead_of_calling_every_round(fake):
    """401이 계속되면 30초 폴링이 매번 호출하지 않는다: 고장 뒤 물러난 동안은 호출 없이 같은 고장을 낸다."""
    fake.token = "new"  # 저장된 토큰이 틀림 (보내는 계정 PAT가 바뀜)
    api = WorksApi(fake.base, lambda: "old", opener=fake.http, clock=fake.now, sleep=fake.advance)
    for _ in range(20):  # 30초 × 20 = 10분
        with pytest.raises(WorksError) as e:
            api.list("CH", base_sec=0, wait=False)
        assert e.value.kind == "auth" and e.value.fault and e.value.sent == "no"
        fake.advance(30)
    assert len(fake.calls) <= 10  # 물러나지 않으면 40회(바퀴마다 401 → 토큰 다시 읽기 → 401)


def test_fault_backoff_ends_and_success_resets(fake):
    tokens = {"v": "old"}
    fake.token = "new"
    api = WorksApi(fake.base, lambda: tokens["v"], opener=fake.http, clock=fake.now, sleep=fake.advance)
    with pytest.raises(WorksError):
        api.list("CH", base_sec=0, wait=False)
    tokens["v"] = "new"  # 사용자가 토큰을 고침
    n = len(fake.calls)
    with pytest.raises(WorksError):
        api.list("CH", base_sec=0, wait=False)  # 아직 물러난 동안: 호출 없음
    assert len(fake.calls) == n
    fake.advance(60)
    api.list("CH", base_sec=0, wait=False)  # 물러남이 끝나면 토큰을 다시 읽어 성공
    fake.token = "newer"
    tokens["v"] = "newer-wrong"
    with pytest.raises(WorksError):
        api.list("CH", base_sec=0, wait=False)
    fake.advance(60)  # 성공이 물러남을 처음(60초)으로 되돌렸다
    tokens["v"] = "newer"
    api.list("CH", base_sec=0, wait=False)



def test_scope_fault_on_one_call_does_not_hold_other_calls(fake):
    """403(scope)은 그 방만의 문제일 수 있다: 봇 전체를 물러나게 하지 않는다(리뷰 12-17 #3). 물러나기는 401·토큰 없음만."""
    fake.next_status("list", 403)
    with pytest.raises(WorksError) as e:
        fake.api.list("CH", base_sec=0, wait=False)
    assert e.value.kind == "scope"
    n = len(fake.calls)
    fake.api.post("CH", "다른 호출은 바로 간다")
    assert len(fake.calls) == n + 1


def test_fault_drops_cached_token_so_fixed_token_is_read(fake):
    """고장 뒤에는 토큰을 다시 읽는다: 403 뒤 사용자가 고친 토큰을 재시작 없이 쓴다(리뷰 12-17 #2)."""
    reads = []

    def reader():
        reads.append(1)
        return fake.token
    api = WorksApi(fake.base, reader, opener=fake.http, clock=fake.now, sleep=fake.advance)
    fake.next_status("list", 403)
    with pytest.raises(WorksError):
        api.list("CH", base_sec=0, wait=False)
    assert len(reads) == 1
    fake.advance(600)
    api.list("CH", base_sec=0, wait=False)
    assert len(reads) == 2


def test_no_token_backs_off_keychain_reads(fake):
    reads = []

    def reader():
        reads.append(1)
        raise WorksError("keychain", "no-token")
    api = WorksApi(fake.base, reader, opener=fake.http, clock=fake.now, sleep=fake.advance)
    for _ in range(20):
        with pytest.raises(WorksError) as e:
            api.list("CH", base_sec=0, wait=False)
        assert e.value.kind == "no-token"
        fake.advance(30)
    assert len(reads) <= 5 and fake.calls == []
