"""Secret redaction for evidence sent to the LLM.

Container logs, event messages and object YAML regularly contain
credentials: connection strings, bearer tokens, API keys printed at startup.
They are scrubbed here before the evidence leaves the backend for a
third-party model. The rules err on the side of over-redacting — a diagnosis
never needs the secret value itself, only that it is present or wrong.

Pass whole texts, not single lines: private keys and YAML values span
several lines. `redact` runs these steps in order:

1. Private keys, also ones cut off at either end, and Authorization headers.
2. YAML and `kubectl describe` entries ("key: value" alone on a line), where
   the value is the rest of the line plus its continuation lines.
3. Passwords in URLs.
4. "key=value", "key: value" and JSON fields anywhere in a line.
5. Tokens recognisable without a key name (JWTs, AWS keys...).

Logs are untrusted input, so each step does a bounded amount of work per
character: no text may make redaction take quadratic time.
"""

import re
from typing import Optional

REDACTED = "[REDACTED]"


# --- Which names hold secrets, and which values are harmless ---

_SECRET_NAME = re.compile(
    r"(?i:password|passwd|passphrase|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key"
    r"|[_.-]pass(?![a-z]))|[a-z]Pass(?![a-z])"
)
# Names that point at a Secret or configure a token. Which Secret a pod uses
# is often the diagnosis. Compared without separators, in lower case.
_REFERENCE_NAME = re.compile(
    r"(?:secretname|secretref|secretkeyref|secretproviderclass|existingsecret|imagepullsecrets?|tokenexpirationseconds)$|^max[a-z]*tokens$"
)
# Error codes and exception classes: "InvalidToken: ...", "app.MissingSecretError: ...".
_ERROR_NAME = re.compile(
    r"(?:^|\.)(?:Invalid|Missing|Expired|Unknown|Unrecognized)[A-Z][A-Za-z0-9]*$"
    r"|[a-z](?:Error|Exception|Failure|Failed|Invalid|Expired|Missing|Mismatch|NotFound)$"
)
# First words that mean "key: value" is an error message, not a credential.
_PROSE = frozenset(
    "a an and are at authentication authorization bad can cannot cluster connection context could crypto decode denied dial "
    "does empty eof error exceeded expected expired failed false for forbidden got has have http https illegal in "
    "incorrect insufficient invalid is it jwt lookup malformed missing mismatch must no none not null object oidc "
    "open parse parsing permission rejected request required revoked rpc server should signature status the timed timeout tls "
    "true unable unauthorized undefined unexpected unknown unset unsupported was wrong x509"
    .split()
)
# Values that say "nothing here" or, in `kubectl describe`, name their source.
_NO_VALUE = re.compile(r"(?:null|true|false|~|\{\}|\[\]|\"\"|''|<nil>|<none>|<unset>)(?=[}\])]{0,50}(?:[\s,\"'\\]|$))|<set to the key ")


def _is_secret(name: str) -> bool:
    return (
        bool(_SECRET_NAME.search(name))
        and not _REFERENCE_NAME.search(re.sub(r"[_.-]", "", name).lower())
        and not _ERROR_NAME.search(name)
    )


def _is_prose(word: str) -> bool:
    return word.lower().rstrip(".,:;!") in _PROSE


# --- 1. Private keys ---

_BEGIN = r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----"
_END = r"-----END [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----"
_WHOLE_KEY = re.compile(rf"{_BEGIN}(?:(?!-----BEGIN ).)*?{_END}", re.S)
# The start marker and key text following it on the same line (with escaped
# or lost newlines).
_KEY_START = re.compile(rf"{_BEGIN}(?:\\+[nr][^\"'\n]*|(?: [A-Za-z0-9+/=]{{16,}})*)")
_KEY_END = re.compile(_END)
_KEY_TEXT = re.compile(r"[A-Za-z0-9+/=]+")
_KEY_HEADER = re.compile(r"(?:Proc-Type|DEK-Info|Version|Comment|Hash|Charset): ")


def _is_key_line(line: str, prefix_words: int) -> bool:
    """True for a line of a private key's body, each line prefixed by e.g. a timestamp."""
    words = line.split()[prefix_words:]
    if not words:
        return True
    return (len(words) == 1 and bool(_KEY_TEXT.fullmatch(words[0]))) or bool(_KEY_HEADER.match(" ".join(words[:2])))


def _redact_private_keys(text: str) -> str:
    if "PRIVATE KEY" not in text:
        return text
    text = _WHOLE_KEY.sub(REDACTED, text)
    if "PRIVATE KEY" not in text:
        return text

    out: "list[str]" = []
    prefix_words: Optional[int] = None  # set while inside a key with no end
    for line in text.split("\n"):
        start, end = _KEY_START.search(line), _KEY_END.search(line)
        if start:
            out.append(_KEY_START.sub(REDACTED, line))
            at_line_end = not line[start.end():].strip("\"' \t")
            prefix_words = len(line[: start.start()].split()) if at_line_end else None
        elif end:
            # Cut off at the start: the lines before this one are the key.
            words = len(line[: end.start()].split())
            while out and REDACTED not in out[-1] and _is_key_line(out[-1], words):
                out.pop()
            out.append(REDACTED + line[end.end():])
            prefix_words = None
        elif prefix_words is not None and _is_key_line(line, prefix_words):
            continue
        else:
            prefix_words = None
            out.append(line)
    return "\n".join(out)


# Authorization headers / bearer tokens.
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
# The same, but only a whole word on the same line. This runs before the steps
# that look for names, so it must not eat the name in `basic DB_PASSWORD="..."`.
_BEARER_WORD = re.compile(
    r"(?i)\b(bearer|basic)[ \t]+[A-Za-z0-9._~+/=-]{8,}(?=[\s)}\]]|[,;](?:\s|$)|\\{0,8}[\"'](?:[\s,;)}\]]|$)|$)"
)


# --- 2. YAML and `kubectl describe` entries ---

_ENTRY = re.compile(
    r"(?P<lead>[ \t]*(?:- +)*)(?P<quote>[\"']?)(?P<name>[A-Za-z0-9_./-]+)(?P=quote)[ \t]*:(?:[ \t]+(?P<value>.*))?$", re.S
)
_QUOTED_ENTRY = re.compile(r"(?:\"(?:\\.|[^\"\\])*\"|'(?:[^']|'')*')(?P<comma>,?)[ \t]*$", re.S)
_BLOCK_HEADER = re.compile(r"[|>][0-9+-]*$")
# "Container ID:  ..." or "image: ...": a line that starts a field of its own.
_LABEL = re.compile(r"[^:\n]+:(?:[ \t]|$)")
_CONFIGMAP_KEY = re.compile(r"[A-Za-z0-9_.-]+:$")
# The next field on a log line, not a word with base64 padding.
_NEXT_FIELD = re.compile(r"(?<![ \t])[ \t]+[A-Za-z0-9_.-]+=(?=[^=\s])")
# kubectl wraps strings longer than about 80 columns.
_WRAP_WIDTH = 75


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _redact_entries(text: str) -> str:
    lines = text.split("\n")
    out: "list[str]" = []
    env_column: Optional[int] = None  # column of a preceding "name: DB_PASSWORD"
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        entry = _ENTRY.match(line)
        if entry is None:
            env_column = None
            out.append(line)
            continue

        name, value, column = entry["name"], (entry["value"] or "").strip(), len(entry["lead"])
        is_env_value = env_column == column and name == "value"
        env_column = column if name == "name" and _is_secret(value.strip("\"',")) else None
        if not is_env_value and not _is_secret(name):
            out.append(line)
            continue

        head = line[: entry.start("value")] if value else line.rstrip() + " "
        if not value:
            if i < len(lines) and lines[i] == "----":  # kubectl describe configmap
                out += [line, "----", REDACTED]
                i = _configmap_value_end(lines, i + 1)
            elif _starts_scalar(lines, i, column):
                out.append(head + REDACTED)
                i = _continuation_end(lines, i, column)
            else:
                out.append(line)  # a nested object, or nothing
            continue

        if _keeps_value(entry, value, is_env_value):
            out.append(line)
            continue
        quoted = _QUOTED_ENTRY.match(value)
        if quoted:
            out.append(f"{head}{value[0]}{REDACTED}{value[0]}{quoted['comma']}")
            continue
        multiline = value[0] in "\"'" or bool(_BLOCK_HEADER.match(value))
        next_field = None if multiline or _is_config(entry) else _NEXT_FIELD.search(value)
        out.append(head + REDACTED + (value[next_field.start() :] if next_field else ""))
        # Plain text also continues when indented or wrapped, but a log line
        # may be followed by a stack trace.
        if multiline or (not _is_trace(lines, i) and (column > 0 or len(line) > _WRAP_WIDTH)):
            i = _continuation_end(lines, i, column)
    return "\n".join(out)


def _keeps_value(entry: "re.Match[str]", value: str, is_env_value: bool) -> bool:
    if _NO_VALUE.match(value):
        return True
    if entry["quote"] and value[0] in "{[":
        return True  # JSON: step 4 looks inside
    if is_env_value:
        return False
    words = value.split(None, 1)
    if not _is_prose(words[0]):
        return False
    # A sentence is an error message in a log, but a passphrase in YAML or an env dump.
    return len(words) == 1 or not _is_config(entry)


def _is_config(entry: "re.Match[str]") -> bool:
    """True for an entry of YAML or an env dump, rather than the start of a log line."""
    return bool(entry["lead"]) or entry["name"].isupper()


def _is_structure(line: str) -> bool:
    """True when `line` is part of a nested object, not a plain value."""
    line = line.strip()
    return line.rstrip(",") in ("{", "[", "}", "]") or bool(_LABEL.match(line) or _JSON_INSIDE.match(line))


def _is_trace(lines: "list[str]", i: int) -> bool:
    return i < len(lines) and lines[i].lstrip().startswith(("at ", 'File "'))


def _belongs_to(line: str, column: int) -> bool:
    """True when a line that is not blank continues the entry at `column`."""
    indent = _indent(line)
    return indent > column or (indent == column and line.lstrip().startswith("- ") and not _is_structure(line))


def _starts_scalar(lines: "list[str]", i: int, column: int) -> bool:
    """True when the value of an entry is plain text on the following line, or a list of plain texts.

    Stops at the first line that rules it out: the lines of a nested object
    are looked at again for each entry inside it.
    """
    if i == len(lines) or not lines[i].strip() or not _belongs_to(lines[i], column) or _is_trace(lines, i):
        return False
    if _is_structure(lines[i]):
        return False
    is_list = lines[i].strip().startswith("- ")
    after_blank = False
    for j in range(i + 1, len(lines)):
        line = lines[j]
        if not line.strip():
            after_blank = True
        elif not _belongs_to(line, column):
            return True
        elif after_blank or not is_list or not line.strip().startswith("- ") or _is_structure(line):
            return False
    return True


def _continuation_end(lines: "list[str]", i: int, column: int) -> int:
    """Index after the lines that belong to the entry at `column`."""
    end = i
    while i < len(lines):
        if lines[i].strip():
            if not _belongs_to(lines[i], column):
                break
            end = i + 1
        i += 1
    return end


def _configmap_value_end(lines: "list[str]", i: int) -> int:
    """Index after a value in `kubectl describe configmap`; values may contain blank lines."""
    start = i
    while i < len(lines):
        if lines[i] == "BinaryData" or lines[i].startswith("Events:"):
            break
        if lines[i + 1 : i + 2] == ["----"] and _CONFIGMAP_KEY.match(lines[i]):
            break
        i += 1
    while i > start and not lines[i - 1].strip():
        i -= 1
    return i


# --- 3. Passwords in URLs ---

_URL = re.compile(r"://\S+")
_PORT = re.compile(r"\d{1,5}(?:/|\\{0,8}[\"'](?:[\s,;}\])]|$)|$)")
_IMAGE_DIGEST = re.compile(r"sha256:[0-9a-f]{8}")


def _redact_url(match: "re.Match[str]") -> str:
    """scheme://user:password@host. One match may hold several URLs."""
    return "://".join(part if i == 0 else _redact_authority(part) for i, part in enumerate(match[0].split("://")))


def _redact_authority(url: str) -> str:
    user = re.match(r"[^:/@]*:", url)
    if user is None or _PORT.match(url, user.end()):
        return url
    at = url.find("@", user.end())
    while at >= 0:
        # The password itself may contain "@": the host starts after the last
        # one before the path.
        host = re.compile(r"[^@/?#\"',]*").match(url, at + 1)
        if host[0] and url[host.end() : host.end() + 1] != "@":
            break
        at = url.find("@", at + 1)
    if at < 0 or _IMAGE_DIGEST.match(url, at + 1):
        return url
    return url[: user.end()] + REDACTED + url[at:]


# --- 4. Fields anywhere in a line ---

# A quote, possibly escaped (JSON logged inside JSON).
_QUOTE = r"\\{0,8}[\"']"
_FIELD = re.compile(
    rf"(?<![A-Za-z0-9_.-])(?P<name>[A-Za-z0-9_.-]+)(?P<quote>{_QUOTE})?[ \t]*(?P<separator>:=|=>|=(?!>)|:(?!=))[ \t\xa0]*"
)
# After `"name": "DB_PASSWORD`, the way to its value.
_ENV_VALUE = re.compile(rf"(?:{_QUOTE})?\s*(?:[,;]\s*)?(?:{_QUOTE})?value(?:{_QUOTE})?[ \t]*[:=][ \t]*")
_ENV_NAME = re.compile(rf"(?:{_QUOTE})?(?P<name>[A-Za-z0-9_.-]+)")
# A value put on its own, indented line.
_NEXT_LINE = re.compile(r"\n[ \t]+(?P<line>\S[^\n]*)")
_OPEN_QUOTE = re.compile(_QUOTE)
_PLAIN_QUOTED = re.compile(r"\"(?:\\.|[^\"\\\n])*\"|'(?:[^'\n]|'')*'")
_JSON_INSIDE = re.compile(rf"\{{\s*(?:{_QUOTE}[A-Za-z0-9_./-]+{_QUOTE}\s*:|$)|\[\s*(?:\{{\s*(?:{_QUOTE}|\}}|$)|$)", re.M)
# A secret-looking word inside a longer name: token-service, password-reset.
_WORKLOAD_NAME = re.compile(r"(?:password|secret|token)s?-(?!(?:id|value|hash|data|key)\b)[a-z][a-z0-9-]*$")
_IMAGE_TAG = re.compile(r":[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}(?=[\s\"'\\,;)\]}:]|@sha256:|$)")
_SERVICE_HOST = re.compile(r"(?:password|secret|token)s?-(?!(?:id|value|hash|data|key)\b)[a-z][a-z0-9-]*(?:\.[a-z0-9-]+)*$")
# With an "@" later on, the digits may be the start of a URL password.
_HOST_PORT = re.compile(r":\d{1,5}(?=[\s\"'\\,;)\]}:/?#]|$)(?!\S{0,200}@)")
_JSON_LIST = re.compile(rf"\[\s*{_QUOTE}[^\]\n]*\]?")
_JSON_BARE = re.compile(r"[^\s,}\]]+")
# An unquoted value. A separator ends it only when another field or a space
# follows, so "a,b" is one value but "a&user=bob" is not.
_VALUE_END = rf"{_QUOTE}(?:[\s,;&}}\])]|$)|[,;&](?:\s|$|(?:{_QUOTE})?[\w.-]{{1,100}}(?:{_QUOTE})?[ \t]{{0,20}}[:=])"
_BARE = re.compile(rf"(?:(?i:bearer|basic)[ \t]+)?(?:(?!{_VALUE_END})\S)+")


def _redact_fields(text: str) -> str:
    out: "list[str]" = []
    done = position = 0
    while True:
        field = _FIELD.search(text, position)
        if field is None:
            out.append(text[done:])
            return "".join(out)
        position = start = field.end()
        name, separator = field["name"], field["separator"]

        is_env_value = False
        if name.lower() == "name":
            env_name = _ENV_NAME.match(text, start)
            env_value = env_name and _is_secret(env_name["name"]) and _ENV_VALUE.match(text, env_name.end())
            if not env_value:
                continue
            position = start = env_value.end()
            is_env_value = True
        elif not (_is_secret(name) or (name.lower() == "pass" and separator == "=")):
            continue

        if separator == ":" and (_is_image(text, field) or _is_host(text, field)):
            continue
        next_line = _NEXT_LINE.match(text, start)
        if next_line:
            if _is_structure(next_line["line"]):
                continue  # a nested object
            start = next_line.start("line")

        replaced = _redact_value(text, start, in_json=bool(field["quote"]), may_be_prose=separator == ":" and not is_env_value)
        if replaced is not None:
            replacement, end = replaced
            out += [text[done:start], replacement]
            done = position = end


def _is_image(text: str, field: "re.Match[str]") -> bool:
    """True for an image such as registry/token:1.2 or token-service:latest."""
    in_path = text[field.start() - 1 : field.start()] == "/"
    # No Kubernetes name is longer than 253 characters.
    is_workload = len(field["name"]) <= 253 and bool(_WORKLOAD_NAME.search(field["name"]))
    return (in_path or is_workload) and bool(_IMAGE_TAG.match(text, field.end("name")))


def _is_host(text: str, field: "re.Match[str]") -> bool:
    """True for a host and port such as http://token:8080/health or token-service.prod:8080."""
    in_url = text.endswith("://", 0, field.start())
    is_service = len(field["name"]) <= 253 and bool(_SERVICE_HOST.search(field["name"]))
    return (in_url or is_service) and bool(_HOST_PORT.match(text, field.end("name")))


def _redact_value(text: str, start: int, in_json: bool, may_be_prose: bool) -> "Optional[tuple[str, int]]":
    """The redacted form of the value at `start` and where it ends, or None to keep it."""
    if text.startswith(REDACTED, start) or _NO_VALUE.match(text, start) or _JSON_INSIDE.match(text, start):
        return None

    opening = _OPEN_QUOTE.match(text, start)
    if opening:
        quote = opening[0]
        if len(quote) == 1:
            plain = _PLAIN_QUOTED.match(text, start)
            end = plain.end() if plain else -1
        else:
            closing = re.compile(rf"(?<!\\){re.escape(quote)}|\n").search(text, opening.end())
            end = closing.end() if closing and closing[0] != "\n" else -1
        if end < 0:  # cut off: hide the rest of the line
            line_end = text.find("\n", start)
            return quote + REDACTED, len(text) if line_end < 0 else line_end
        value = text[opening.end() : end - len(quote)]
        if not value or (may_be_prose and _is_prose(value)):
            return None
        return quote + REDACTED + quote, end

    json_list = _JSON_LIST.match(text, start)
    if json_list:
        return REDACTED, json_list.end()
    bare = (_JSON_BARE if in_json else _BARE).match(text, start)
    if bare is None or (may_be_prose and _is_prose(bare[0])):
        return None
    return REDACTED, bare.end()


# --- 5. Tokens recognisable without a key name ---

_DOTTED = re.compile(r"(?<![A-Za-z0-9_.-])[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2,}")

_TOKEN_PATTERNS: "list[tuple[re.Pattern[str], str]]" = [
    # Well-known key formats.
    (re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), REDACTED),  # AWS access key id
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), REDACTED),  # GitHub tokens
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), REDACTED),  # Slack tokens
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), REDACTED),  # OpenAI/Anthropic-style keys
]


def _redact_jwt(match: "re.Match[str]") -> str:
    parts = match[0].split(".")
    i = 0
    while i + 2 < len(parts):
        start = parts[i].find("eyJ")
        if start >= 0 and len(parts[i]) - start >= 8 and len(parts[i + 1]) >= 5 and len(parts[i + 2]) >= 5:
            parts[i : i + 3] = [parts[i][:start] + REDACTED]
        i += 1
    return ".".join(parts)


def redact(text: str) -> str:
    """Return `text` with likely secrets replaced by [REDACTED]."""
    if not text:
        return text
    text = re.sub(r"(?<!\r)\r+\n", "\n", text)
    text = _redact_private_keys(text)
    text = _BEARER_WORD.sub(r"\1 " + REDACTED, text)
    text = _redact_entries(text)
    text = _URL.sub(_redact_url, text)
    text = _redact_fields(text)
    text = _BEARER.sub(r"\1 " + REDACTED, text)
    text = _DOTTED.sub(_redact_jwt, text)
    for pattern, replacement in _TOKEN_PATTERNS:
        text = pattern.sub(replacement, text)
    return text
