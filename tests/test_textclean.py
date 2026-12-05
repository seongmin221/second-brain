from __future__ import annotations

import pytest

from sb.textclean import REDACTED, clean_obj, clean_text, redact, strip_code_blocks


def test_code_block_replaced():
    t = "앞\n```python\na = 1\nb = 2\n```\n뒤"
    assert strip_code_blocks(t) == "앞\n[코드 2줄 생략]\n뒤"


def test_tilde_fence_and_longer_fence():
    assert strip_code_blocks("~~~\nx\n~~~") == "[코드 1줄 생략]"
    assert strip_code_blocks("````\n```\nx\n````") == "[코드 2줄 생략]"


def test_unclosed_fence_to_end():
    assert strip_code_blocks("앞\n```\nx\ny") == "앞\n[코드 2줄 생략]"


def test_inline_code_kept():
    assert strip_code_blocks("`sb-note` 실행") == "`sb-note` 실행"


def test_empty_block():
    assert strip_code_blocks("```\n```") == "[코드 0줄 생략]"


def test_indented_fence_up_to_three_spaces():
    assert strip_code_blocks("   ```\nx\n   ```\n끝") == "[코드 1줄 생략]\n끝"


def test_two_blocks():
    assert strip_code_blocks("```\na\n```\n중간\n```\nb\nc\n```") == "[코드 1줄 생략]\n중간\n[코드 2줄 생략]"


@pytest.mark.parametrize("secret", [
    "ghp_" + "a" * 36, "github_pat_" + "A1_" * 10, "xoxb-1234567890-abcdef",
    "xapp-1-A0-123-abcdef", "AKIA" + "A" * 16, "sk-ant-" + "x" * 30, "sk-" + "y" * 32,
    "AIza" + "a" * 35, "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.SflKxwRJSMeKKF2QT4fw",
    "Bearer " + "t" * 30,
])
def test_tokens_redacted(secret):
    out = redact(f"값은 {secret} 입니다")
    assert secret not in out and REDACTED in out


def test_key_value_keeps_key():
    assert redact("password=hunter2 그리고") == "password=[REDACTED] 그리고"
    assert redact("API_KEY: abc123") == "API_KEY: [REDACTED]"


def test_private_key_block():
    t = "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----"
    assert redact(t) == REDACTED


def test_plain_korean_unchanged():
    assert redact("D68 본문 정리를 확인하자") == "D68 본문 정리를 확인하자"


def test_clean_text_does_both():
    assert clean_text("token=abc\n```\nx\n```") == "token=[REDACTED]\n[코드 1줄 생략]"


def test_clean_obj_nested():
    assert clean_obj({"a": ["token: abc123"], "k": 1}) == {"a": ["token: [REDACTED]"], "k": 1}
