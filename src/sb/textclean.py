"""수집함 자유 텍스트 정리: 펜스 코드 블록 생략, 알려진 형식의 비밀값 가림 (D68, F5).
모든 비밀값을 막는다고 가정하지 않는다."""
from __future__ import annotations

import re
from typing import Any, List

REDACTED = "[REDACTED]"

_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})")

# 토큰 앞은 영숫자·'_'·'-'가 아니어야 한다: task-management-…, risk-assessment-… 같은 낱말 속 "sk-"를 가리지 않게.
_B = r"(?<![A-Za-z0-9_-])"
_TOKEN_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(_B + r"gh[opsu]_[A-Za-z0-9]{20,}"),
    re.compile(_B + r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(_B + r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(_B + r"xapp-[A-Za-z0-9-]{10,}"),
    re.compile(_B + r"AKIA[0-9A-Z]{16}"),
    re.compile(_B + r"sk-ant-[A-Za-z0-9_-]{20,}"),
    re.compile(_B + r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(_B + r"AIza[0-9A-Za-z_-]{35}"),
    re.compile(_B + r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{20,}"),
]
# 앞은 \b 대신 "영숫자가 아님"으로 본다: DB_PASSWORD=, AWS_SECRET_ACCESS_KEY=, client_secret: 처럼 '_' 뒤에 오는 키도 잡는다.
# JSON의 "password": "값"도 잡도록 키 뒤 따옴표와 따옴표로 감싼 값을 받는다.
# 키와 값은 같은 줄에 있어야 한다: "password:\n다음 줄"의 다음 줄 첫 낱말을 가리지 않게 공백은 [ \t]만 받는다.
_KEY_VALUE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)"
    r"([\"']?[ \t]*[:=][ \t]*)(?:\"[^\"\n]*\"|'[^'\n]*'|\S+)")


def strip_code_blocks(text: str) -> str:
    lines = text.split("\n")
    out: List[str] = []
    i = 0
    while i < len(lines):
        m = _FENCE_OPEN.match(lines[i])
        # "```ls```"처럼 한 줄 안에서 닫히는 백틱은 펜스가 아니라 인라인 코드다 (CommonMark: 백틱 펜스의 info에는 백틱이 없다).
        if m and m.group(1)[0] == "`" and "`" in lines[i][m.end():]:
            m = None
        if not m:
            out.append(lines[i])
            i += 1
            continue
        fence = m.group(1)
        close = re.compile(r"^ {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*$")
        j = i + 1
        while j < len(lines) and not close.match(lines[j]):
            j += 1
        out.append(f"[코드 {j - i - 1}줄 생략]")
        i = j + 1
    return "\n".join(out)


def redact(text: str) -> str:
    for pat in _TOKEN_PATTERNS:
        text = pat.sub(REDACTED, text)
    return _KEY_VALUE.sub(lambda m: m.group(1) + m.group(2) + REDACTED, text)


def clean_text(text: str) -> str:
    return redact(strip_code_blocks(text))


def clean_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return clean_text(obj)
    if isinstance(obj, list):
        return [clean_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: clean_obj(v) for k, v in obj.items()}
    return obj
