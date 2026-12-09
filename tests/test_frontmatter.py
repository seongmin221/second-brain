from __future__ import annotations

import pytest

from sb.frontmatter import FrontmatterError, dump, parse, parse_detailed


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
    for bad in ("a: |\n  x", "a: >\n  x", "a: &x 1", "a: *x", "a: \"x", "a: [x", "a:\n  - [x", "a: {b",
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


# ---- 리뷰 4-4 불변식: parse가 받은 것은 모두 dump가 쓸 수 있고, 다시 parse하면 같은 값이다 ----

import random  # noqa: E402

_RAW_VALUES = [
    "", "a", "hello world", "한글 값", "1", "-3", "+5", "007", "1.5", "1.", ".5", "-0.0", "1e5", "0x1f", "1_000",
    "true", "True", "FALSE", "yes", "No", "null", "~", "NULL", '"q"', '"a: b"', '"esc \\" q"', "'it''s'", "'a'",
    "a: b", "a #c", "#x", "a#b", "- x", "-", "?", "@x", "%y", "`t`", "|", ">", "&a", "*a", "!t", "{a: 1}", "[]",
    "[a, b]", "[a, 'b, c', 1, true, null]", "[[a]]", "[a, [b]]", "[a", "'unclosed", '"unclosed', "9" * 400 + ".0",
    "nan", "inf", ".inf", "-.inf", "a:", "x:y", "2026-12-07", "12:30", "a, b", "[ ]", "[a,]", "[,]", "' '", '""',
    "[[노트]]", "[[a]] # c", "{a}", "{}", "[a, {b: 1}]", "['x, [y']", "[\"[\"]",  # 리뷰 5-6: 지원 밖 흐름 모양
]
_KEYS = ["id", "tags", "summary", "a b", "한글", "x-y", "k_1", "aliases"]


def _typed(x):
    """1과 True, 1과 1.0을 다르게 보려고 타입을 붙인다."""
    if isinstance(x, list):
        return ("list", [_typed(i) for i in x])
    if isinstance(x, dict):
        return ("dict", sorted((k, _typed(v)) for k, v in x.items()))
    return (type(x).__name__, x)


def _random_doc(rng):
    lines = ["---"]
    for key in rng.sample(_KEYS, rng.randint(0, 5)):
        shape = rng.random()
        if shape < 0.55:
            lines.append(f"{key}: {rng.choice(_RAW_VALUES)}".rstrip() if rng.random() < 0.9 else f"{key}:")
        else:
            lines.append(f"{key}:")
            indent = rng.choice(["  ", "", "    "])
            for _ in range(rng.randint(0, 3)):
                lines.append(f"{indent}- {rng.choice(_RAW_VALUES)}".rstrip())
        if rng.random() < 0.1:
            lines.append(rng.choice(["# 주석", "", "   "]))
    lines.append("---")
    body = rng.choice(["", "본문\n", "\n앞 빈 줄\n", "---\n가짜 구분\n"])
    return "\n".join(lines) + "\n" + body


def test_parse_accepts_only_dumpable_roundtrip():
    rng = random.Random(20261209)
    ok = flow_text = 0
    for _ in range(4000):
        text = _random_doc(rng)
        try:
            meta, body = parse(text)
        except FrontmatterError:
            continue
        ok += 1
        values = [x for v in meta.values() for x in (v if isinstance(v, list) else [v])]
        flow_text += any(isinstance(x, str) and x[:1] in "[{" for x in values)
        out = dump(meta, body)  # ValueError가 나면 parse가 dump가 못 쓰는 것을 받은 것이다
        again = parse(out)
        assert _typed(again[0]) == _typed(meta), text
        assert again[1] == body, text
        assert dump(*again) == out, text
    assert ok > 1500  # 의미 있는 수의 입력이 통과했다
    assert flow_text > 200  # 글자 그대로 읽은 흐름 모양(블록 항목 `- [a, b]` 등)도 충분히 왕복했다


@pytest.mark.parametrize("text,value", [
    ("---\ntags:\n  - [a, b]\n---\n", ["[a, b]"]),          # 블록 항목의 흐름 리스트
    ("---\ntags:\n  - [[노트]]\n  - x\n---\n", ["[[노트]]", "x"]),  # 따옴표 없는 위키링크
    ("---\ntags:\n  - {a: 1}\n---\n", ["{a: 1}"]),
    ("---\ntags:\n  - [a] # 주석\n---\n", ["[a]"]),
    ("---\ntags: [[a]]\n---\n", "[[a]]"),                     # 중첩을 담은 흐름 리스트
    ("---\ntags: [a, [b]]\n---\n", "[a, [b]]"),
    ("---\ntags: {a: 1}\n---\n", "{a: 1}"),                   # 흐름 맵
])
def test_unsupported_flow_read_as_text(text, value):
    """리뷰 5-6: 지원 밖 한 줄 흐름 모양은 노트를 거부하지 않고 글자 그대로 읽는다. 다시 쓰면 따옴표가 붙고 왕복한다."""
    meta, _ = parse(text)
    assert meta["tags"] == value
    assert parse_detailed(text)[2] == ["tags"]  # 글자 그대로 읽은 키를 알려 준다 (리뷰 6-5)
    assert parse_detailed(dump(meta, ""))[2] == []  # 따옴표로 쓴 글은 그냥 글이다
    out = dump(meta, "")
    assert parse(out)[0] == meta and dump(*parse(out)) == out


@pytest.mark.parametrize("text", ["---\ntags:\n  - - x\n---\n", "---\ntags:\n  - a: 1\n---\n"])
def test_block_nesting_still_rejected(text):
    """여러 줄로 이어질 수 있는 블록 중첩은 일부만 읽으면 틀리므로 거부한다."""
    with pytest.raises(FrontmatterError):
        parse(text)


def test_huge_float_stays_text():
    text = "---\nweight: " + "9" * 400 + ".0\n---\n"
    meta, _ = parse(text)
    assert isinstance(meta["weight"], str) and parse(dump(meta, ""))[0] == meta


def test_dump_parse_roundtrip_values():
    """반대 방향: dump가 쓸 수 있는 값은 parse가 같은 값으로 읽는다."""
    rng = random.Random(7)
    chars = list("ab 한:#-'\"[]{},&*!|>%@`?~\\\t") + ["\n"]
    for _ in range(3000):
        kind = rng.random()
        if kind < 0.4:
            v = "".join(rng.choice(chars) for _ in range(rng.randint(0, 8)))
            if "\n" in v:
                v = v.replace("\n", " ")
        elif kind < 0.55:
            v = rng.randint(-10**6, 10**6)
        elif kind < 0.7:
            v = rng.uniform(-1e6, 1e6) * rng.choice([1, 1e-12, 1e12])
        elif kind < 0.8:
            v = rng.choice([True, False, None])
        else:
            v = [rng.choice(["x", "a b", "1", 2, 2.5, True, None, "'q'", "- y"]) for _ in range(rng.randint(0, 3))]
        meta = {"k": v}
        assert _typed(parse(dump(meta, ""))[0]) == _typed(meta), repr(v)
