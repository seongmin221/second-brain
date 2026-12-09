"""노트 frontmatter: 노트 스키마에 필요한 YAML 부분집합만 읽고 쓴다 (PyYAML 없이).

사람이 Obsidian Properties로 고친 노트도 읽는다. 받는 형식은 평문, 큰따옴표(JSON 규칙), 작은따옴표,
true/false, 정수·소수, 빈 값(None), 흐름 리스트 `[a, "b"]`, 블록 리스트(`key:` 다음 줄들의 `  - 값`),
주석 줄이다. 그 밖의 형식(중첩 맵, `|`·`>` 블록, 앵커 등)은 FrontmatterError다. 날짜는 문자열로 둔다.

한 줄로 끝나는 흐름 모양 가운데 받는 것은 "키 값 자리의, 스칼라만 담은 흐름 리스트"뿐이다. 그 밖의 한 줄 흐름
모양(블록 항목 `- [a, b]`·`- {a: 1}`, 중첩을 담은 `[[노트]]`·`[a, [b]]`, 흐름 맵 `{a: 1}`)은 노트를 거부하지 않고
글자 그대로 글로 읽는다 (리뷰 5-6. Obsidian의 따옴표 없는 위키링크 `[[노트]]`가 흔하다). dump는 이런 글을
따옴표로 감싸므로 parse→dump→parse 왕복은 같은 값이다(리뷰 4-4의 불변식). 여러 줄로 이어질 수 있는 블록 중첩
(`- - x`, `- a: b`)은 일부만 읽으면 틀리므로 여전히 거부한다.
글자 그대로 읽은 키는 parse_detailed가 알려 준다. 다시 쓰면 Obsidian에서 맵·리스트였던 값이 글로 바뀌므로,
NoteStore는 그런 노트를 고치지 않는다 (리뷰 6-5).
"""
from __future__ import annotations

import json
import math
import re
from decimal import Decimal
from typing import Any, List, Optional, Tuple

KEY_ORDER = ("id", "type", "tier", "summary", "created", "modified", "tags", "keywords", "source", "pinned",
             "kind", "project", "sessions", "signals", "explicit", "supports", "weight", "evidence",
             "counter_evidence", "confidence", "supersedes", "archived_at", "archived_reason")

_DELIM = "---"
_KEY_RE = re.compile(r"^([^\s#\-:'\"][^:]*?):(?:[ \t]+(.*?))?[ \t]*$")
_ITEM_RE = re.compile(r"^[ \t]*-(?:[ \t]+(.*?))?[ \t]*$")
_INT_RE = re.compile(r"^[-+]?\d+$")
_FLOAT_RE = re.compile(r"^[-+]?(\d+\.\d*|\.\d+)$")
_NUMBERISH_RE = re.compile(r"^[-+]?(\d[\d_]*(\.\d*)?|\.\d+)([eE][-+]?\d+)?$|^0[xob]", re.I)
_RESERVED_START = "|>&*!"
_QUOTE_START = set("-?:,[]{}#&*!|>'\"%@`")
_SPECIAL_WORDS = {"true", "false", "null", "~", "yes", "no", "on", "off"}


class FrontmatterError(Exception):
    pass


def _err(lineno: int, msg: str) -> FrontmatterError:
    return FrontmatterError(f"frontmatter {lineno}번째 줄: {msg}")


def _strip_comment(value: str) -> str:
    """평문 값 끝의 ` #…` 주석을 뗀다."""
    idx = value.find(" #")
    return value[:idx].rstrip() if idx >= 0 else value


class _Literal(str):
    """지원 밖 모양을 글자 그대로 읽은 값의 표시. parse_detailed 안에서만 쓰고 밖으로는 보통 str로 내보낸다."""


class _Nested(Exception):
    """흐름 리스트 안에 괄호(중첩)가 있음: 값 전체를 글자 그대로 읽는다."""


def _split_flow(inner: str, lineno: int) -> List[str]:
    items, buf, quote, i = [], "", None, 0
    while i < len(inner):
        c = inner[i]
        if quote:
            buf += c
            if c == "\\" and quote == '"' and i + 1 < len(inner):
                buf += inner[i + 1]
                i += 1
            elif c == quote:
                if quote == "'" and inner[i + 1:i + 2] == "'":
                    buf += "'"
                    i += 1
                else:
                    quote = None
        elif c in "\"'":
            quote = c
            buf += c
        elif c == ",":
            items.append(buf.strip())
            buf = ""
        elif c in "[]{}":
            raise _Nested()
        else:
            buf += c
        i += 1
    if quote:
        raise _err(lineno, "닫히지 않은 따옴표")
    if buf.strip() or items:
        items.append(buf.strip())
    return items


def _value(raw: str, lineno: int) -> Any:
    """키 바로 뒤의 값. 리스트(흐름 리스트)는 여기서만 만든다. 리스트의 항목은 _scalar라 리스트가 될 수 없다.
    그래서 parse가 내는 값은 모두 dump가 쓸 수 있다(스칼라, 또는 스칼라의 리스트) (리뷰 4-4)."""
    v = raw.strip()
    if v[:1] == "[":
        if not v.endswith("]"):
            raise _err(lineno, "닫히지 않은 흐름 리스트")
        try:
            items = _split_flow(v[1:-1], lineno)
        except _Nested:
            return _Literal(v)  # 지원 밖 한 줄 흐름 모양: 글자 그대로 (리뷰 5-6)
        return [_scalar(item, lineno, in_flow=True) for item in items]
    return _scalar(raw, lineno)


def _scalar(raw: str, lineno: int, in_flow: bool = False) -> Any:
    """스칼라 하나(None·bool·int·유한한 float·str). 리스트를 내지 않는다."""
    v = raw.strip()
    if v == "" or v in ("~", "null", "Null", "NULL"):
        return None
    if v[0] == '"':
        if not v.endswith('"') or len(v) < 2:
            raise _err(lineno, "닫히지 않은 큰따옴표")
        try:
            out = json.loads(v)
        except ValueError as e:
            raise _err(lineno, f"큰따옴표 값을 해석하지 못함 ({e})") from e
        if not isinstance(out, str):  # pragma: no cover - "로 시작해 "로 끝나면 문자열이다
            raise _err(lineno, "큰따옴표 값이 문자열이 아님")
        return out
    if v[0] == "'":
        if not v.endswith("'") or len(v) < 2:
            raise _err(lineno, "닫히지 않은 작은따옴표")
        inner = v[1:-1]
        if "'" in inner.replace("''", ""):
            raise _err(lineno, "작은따옴표 값 안의 ' 는 ''로 써야 함")
        return inner.replace("''", "'")
    if v[0] in "[{":  # 블록 항목의 `[…]`·`{…}`, 키 값의 `{…}`: 지원 밖 한 줄 흐름 모양이라 글자 그대로 (리뷰 5-6)
        if not in_flow:
            v = _strip_comment(v)
        if not v.endswith("]" if v[0] == "[" else "}"):
            raise _err(lineno, "닫히지 않은 흐름 모양")
        return _Literal(v)
    if v[0] in _RESERVED_START:
        raise _err(lineno, f"지원하지 않는 형식: {v[:20]!r}")
    if not in_flow:
        v = _strip_comment(v)
    if ": " in v or v.endswith(":"):
        raise _err(lineno, f"평문 값에 ': '가 있음 (따옴표로 감싸야 함): {v[:40]!r}")
    if v in ("true", "True", "TRUE"):
        return True
    if v in ("false", "False", "FALSE"):
        return False
    if _INT_RE.match(v):
        return int(v)
    if _FLOAT_RE.match(v):
        f = float(v)
        return f if math.isfinite(f) else v  # 너무 큰 수(inf)는 dump가 쓸 수 없으므로 글로 둔다
    return v


def parse(text: str) -> Tuple[dict, str]:
    """(meta, body). 첫 줄이 `---`가 아니면 ({}, text). 닫는 `---` 바로 뒤의 빈 줄 하나는 구분으로 보고 뗀다."""
    meta, body, _ = parse_detailed(text)
    return meta, body


def parse_detailed(text: str) -> Tuple[dict, str, List[str]]:
    """parse와 같고, 지원 밖 모양을 글자 그대로 읽은 키 목록을 더 돌려준다 (리뷰 6-5)."""
    lines = text.split("\n")
    if lines[0].rstrip("\r") != _DELIM:
        return {}, text, []
    end = None
    for i in range(1, len(lines)):
        if lines[i].rstrip("\r") == _DELIM:
            end = i
            break
    if end is None:
        raise _err(1, "닫는 --- 가 없음")
    meta: dict = {}
    key: Optional[str] = None  # 블록 리스트를 받을 수 있는 키 (값이 비어 있던 키)
    key_line = 0
    for i in range(1, end):
        lineno = i + 1
        line = lines[i].rstrip("\r")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if line[0] in " \t-":
            m = _ITEM_RE.match(line)
            if m is None or key is None:
                raise _err(key_line if key is not None else lineno,
                           "중첩 맵이나 들여쓴 값은 지원하지 않음" if key is not None else "키가 없는 줄")
            if meta[key] is None:
                meta[key] = []
            if not isinstance(meta[key], list):  # pragma: no cover - key는 값이 빈 키만 가리킨다
                raise _err(lineno, "리스트가 아닌 값 뒤의 항목")
            item = m.group(1) or ""
            if item.startswith("- ") or item == "-":
                raise _err(lineno, "중첩 리스트는 지원하지 않음")
            if item[:1] not in ('"', "'", "[", "{") and re.match(r"^[^\s]+:( |$)", item):
                raise _err(key_line, "리스트 안의 맵은 지원하지 않음")
            meta[key].append(_scalar(item, lineno, in_flow=False))
            continue
        m = _KEY_RE.match(line)
        if m is None:
            raise _err(lineno, f"해석할 수 없는 줄: {line[:40]!r}")
        name, raw = m.group(1).strip(), m.group(2)
        if name in meta:
            raise _err(lineno, f"키가 두 번 나옴: {name}")
        meta[name] = _value(raw or "", lineno)
        key = name if (raw is None or raw.strip() == "") else None
        key_line = lineno
    body = "\n".join(lines[end + 1:])
    if body.startswith("\n"):
        body = body[1:]
    elif body.startswith("\r\n"):
        body = body[2:]
    literal: List[str] = []
    for name, v in meta.items():
        items = v if isinstance(v, list) else [v]
        if any(isinstance(x, _Literal) for x in items):
            literal.append(name)
            meta[name] = [str(x) if isinstance(x, _Literal) else x for x in v] if isinstance(v, list) else str(v)
    return meta, body, literal


def _needs_quote(s: str) -> bool:
    if s == "" or s != s.strip() or "\n" in s or "\r" in s or "\t" in s:
        return True
    if ": " in s or " #" in s or s.endswith(":"):
        return True
    if s[0] in _QUOTE_START:
        return True
    if s.lower() in _SPECIAL_WORDS:
        return True
    return bool(_NUMBERISH_RE.match(s))


def _dump_float(v: float, key: str) -> str:
    """지수 표기를 쓰지 않는다(parse가 1e-05를 문자열로 읽으므로). inf·nan은 거부한다 (리뷰 2-10)."""
    if math.isinf(v) or math.isnan(v):
        raise ValueError(f"frontmatter에 쓸 수 없는 값 ({key}): {v!r}")
    text = format(Decimal(repr(v)), "f")  # repr의 가장 짧은 자릿수를 그대로 자리 표기로
    return text if "." in text else text + ".0"


def _dump_scalar(v: Any, key: str) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return repr(v)
    if isinstance(v, float):
        return _dump_float(v, key)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False) if _needs_quote(v) else v
    raise ValueError(f"frontmatter에 쓸 수 없는 값 ({key}): {type(v).__name__}")


def dump(meta: dict, body: str) -> str:
    """KEY_ORDER 순서, 그 밖의 키는 원래 순서대로 뒤에. 리스트는 블록 형식(Obsidian과 같음).
    닫는 `---` 뒤에 빈 줄 하나를 두고 body를 붙인다 (parse가 그 빈 줄을 뗀다)."""
    keys = [k for k in KEY_ORDER if k in meta] + [k for k in meta if k not in KEY_ORDER]
    out = [_DELIM]
    for k in keys:
        v = meta[k]
        if isinstance(v, (list, tuple)):
            if not v:
                out.append(f"{k}: []")
                continue
            out.append(f"{k}:")
            for item in v:
                if isinstance(item, (list, tuple, dict)):
                    raise ValueError(f"frontmatter 리스트 안에 리스트·맵을 쓸 수 없음 ({k})")
                text = _dump_scalar(item, k)
                out.append(f"  - {text}" if text != "" else "  -")
            continue
        text = _dump_scalar(v, k)
        out.append(f"{k}: {text}" if text != "" else f"{k}:")
    out.append(_DELIM)
    return "\n".join(out) + "\n\n" + body
