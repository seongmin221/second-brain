from __future__ import annotations

import pytest

from sb.frontmatter import FrontmatterError, dump, parse


def test_parse_obsidian_block_list():
    meta, body = parse("---\nid: 20261207-ab12\ntags:\n  - 설계\n  - sb\nsummary: 한글 요약\ncreated: 2026-12-07\n---\n본문\n")
    assert meta == {"id": "20261207-ab12", "tags": ["설계", "sb"], "summary": "한글 요약", "created": "2026-12-07"}
    assert body == "본문\n"


def test_plain_value_with_colon_space_errors():
    with pytest.raises(FrontmatterError):
        parse("---\nsummary: a: b\n---\n")


def test_parse_values():
    text = ("---\n# 주석\nq: \"a\\\"b\"\ns: 'it''s'\nt: true\nf: false\nn: 3\nx: 0.5\ne:\n"
            "fl: [a, \"b c\", 'd,e']\nempty: []\nu: C# 언어\nc: plain # 주석\n---\n")
    meta, body = parse(text)
    assert meta == {"q": 'a"b', "s": "it's", "t": True, "f": False, "n": 3, "x": 0.5, "e": None,
                    "fl": ["a", "b c", "d,e"], "empty": [], "u": "C# 언어", "c": "plain"}
    assert body == ""


def test_block_list_without_indent_and_quoted_items():
    meta, _ = parse("---\naliases:\n- \"A: b\"\n- 'c'\n-\n---\n")
    assert meta == {"aliases": ["A: b", "c", None]}


def test_unknown_construct_errors():
    with pytest.raises(FrontmatterError) as ei:
        parse("---\na:\n  b: 1\n---\n")
    assert "2" in str(ei.value)
    for bad in ("a: |\n  x", "a: >\n  x", "a: &x 1", "a: *x", "a: {b: 1}", "a: [[1]]", "a: \"x",
                "a:\n  - - x", "a:\n  - b: 1", "a: 1\na: 2", "  x: 1"):
        with pytest.raises(FrontmatterError):
            parse(f"---\n{bad}\n---\n")


def test_unclosed_frontmatter_errors():
    with pytest.raises(FrontmatterError):
        parse("---\na: 1\n본문\n")


def test_no_frontmatter():
    assert parse("본문") == ({}, "본문")
    assert parse("") == ({}, "")


def test_roundtrip_keeps_unknown_keys():
    meta = {"id": "x", "type": "lesson", "aliases": ["A"], "summary": "true", "weight": 2}
    assert parse(dump(meta, "본문\n")) == (meta, "본문\n")


@pytest.mark.parametrize("value", ["true", "12", "- x", "a: b", "", " lead", "a #b", "x:", "null", "~",
                                   "1.5", "#tag", "[x]", "'q'", "\"q\"", "줄\n바꿈", "2026-12-07", "한글 요약",
                                   "C# 언어", "he said \"x\"", "@at", "100%"])
def test_string_roundtrip(value):
    meta = {"summary": value, "tags": [value, "b"]}
    assert parse(dump(meta, ""))[0] == meta


def test_roundtrip_body_variants():
    for body in ("", "\n", "본문", "\n\n본문\n", "a\n---\nb\n"):
        assert parse(dump({"id": "x"}, body)) == ({"id": "x"}, body)


def test_dump_order_and_quotes():
    meta = {"zzz": 1, "summary": "한글 요약", "id": "x", "tags": ["true", "12", "- x", "a: b"], "type": "lesson",
            "pinned": False, "supersedes": None, "keywords": []}
    text = dump(meta, "본문\n")
    assert text == ("---\nid: x\ntype: lesson\nsummary: 한글 요약\ntags:\n  - \"true\"\n  - \"12\"\n  - \"- x\"\n"
                    "  - \"a: b\"\nkeywords: []\npinned: false\nsupersedes:\nzzz: 1\n---\n\n본문\n")


def test_dump_rejects_nested():
    with pytest.raises(ValueError):
        dump({"a": {"b": 1}}, "")


@pytest.mark.parametrize("value", [1e-05, 0.1, 1e16, -2.5e-7, 123.456, 1.0])
def test_float_roundtrip(value):
    """리뷰 2-10: 지수 표기를 쓰지 않아 float가 float로 돌아온다."""
    text = dump({"weight": value}, "")
    assert "e" not in text.split("weight: ")[1].split("\n")[0].lower()
    got = parse(text)[0]["weight"]
    assert isinstance(got, float) and got == value


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_dump_rejects_inf_nan(value):
    with pytest.raises(ValueError):
        dump({"weight": value}, "")
