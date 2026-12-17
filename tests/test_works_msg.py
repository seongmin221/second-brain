from __future__ import annotations

import pytest

from sb.messenger.works_msg import (base_time, escape, parse_key, read_msg, split_chunks, time_sec, to_plain,
                                    unescape, works_key, works_len)


def test_key_roundtrip():
    k = works_key(1765850000, "thr1", 7)
    assert k == "W:1765850000:thr1:0000000007"
    assert parse_key(k) == (1765850000, "thr1", 7)
    assert parse_key("1700.0001") is None
    assert parse_key("W:1765850000") is None
    with pytest.raises(ValueError):
        works_key(1, "a:b", 1)


def test_escape_roundtrip():
    assert escape("a<b>&c") == "a&lt;b&gt;&amp;c"
    assert unescape(escape("a<b>&c &amp;")) == "a<b>&c &amp;"
    assert works_len("<가>") == 9


def test_read_msg_normalizes():
    m = {"channelId": "CH", "messageId": "3", "messageType": "NORMAL", "sender": {"id": "UME", "type": "USER"},
         "content": "a &lt;b&gt;", "createdTime": "2026-12-16T10:00:05+09:00", "threadChannelId": "thr1"}
    w = read_msg(m, "CH")
    assert (w.id, w.sender_type, w.content, w.thread_room) == (3, "user", "a <b>", "thr1")
    assert w.sec == time_sec("2026-12-16T10:00:05+09:00") and w.key == works_key(w.sec, "CH", 3)
    assert read_msg({**m, "messageId": "x"}, "CH") is None
    assert read_msg({**m, "createdTime": None}, "CH") is None
    assert read_msg({**m, "messageId": 4}, "CH").id == 4
    assert base_time(w.sec) == "2026-12-16T10:00:05+09:00"


def test_split_counts_escaped_length():
    text = "\n".join(["<&>" * 100] * 20)  # escape 전 6,000자, escape 뒤 26,000자
    parts = split_chunks(text, head_room=12)
    assert len(parts) > 1 and all(works_len(p) + 12 <= 2000 for p in parts)
    assert parts[0].startswith(f"(1/{len(parts)})\n")
    assert split_chunks("짧음") == ["짧음"]


def test_split_long_single_line_and_drops_boundary_blanks():
    parts = split_chunks("가" * 4500)
    assert len(parts) == 3 and all(works_len(p) <= 2000 for p in parts)
    body = "".join(p.split("\n", 1)[1] for p in parts)
    assert body == "가" * 4500
    parts = split_chunks(("a" * 1500 + "\n\n") * 3)
    assert all(not p.endswith("\n") and p.split("\n", 1)[1] for p in parts)


def test_to_plain_report_syntax():
    md = "# 2026-12-16 보고 (회사)\n\n## 단기기억\n### 교훈\n1. [[노트]] — 이유\n- 기기 m"
    assert to_plain(md) == "■ 2026-12-16 보고 (회사)\n\n[단기기억]\n[교훈]\n1. 「노트」 — 이유\n· 기기 m"


def test_split_drops_whitespace_only_chunks():
    from sb.messenger.works_msg import split_chunks
    parts = split_chunks("가" * 1990 + "\n" + " " * 1993 + "\n" + "나")
    assert all(p.split("\n", 1)[1].strip() for p in parts)
    assert parts[-1].endswith("나") and parts[0].startswith("(1/2)\n")
