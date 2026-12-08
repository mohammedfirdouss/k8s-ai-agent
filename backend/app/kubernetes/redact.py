"""Secret redaction for evidence sent to the LLM.

Container logs, event messages and object YAML regularly contain
credentials: connection strings, bearer tokens, API keys printed at startup.
They are scrubbed here before the evidence leaves the backend for a
third-party model. Patterns err on the side of over-redacting — a diagnosis
never needs the secret value itself, only that it is present or wrong.

Pass whole texts, not single lines: private keys, YAML env entries and
ConfigMap values span several lines.

Logs are untrusted input, so repetitions that can be retried from many
positions are bounded: no text may make redaction take quadratic time.
"""

import re

REDACTED = "[REDACTED]"

# A secret-looking key name, from the telling word to its end. Whatever comes
# before that word (the DB_ of DB_PASSWORD) does not matter.
_SECRET_KEY = (
    r"(?:password|passwd|passphrase|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key"
    r"|(?<=[_-])pass(?![a-z]))[a-z0-9_.-]{0,100}"
)

# A quote, possibly escaped (JSON logged inside JSON).
_QUOTE = r"\\{0,8}[\"']"
_SPACES = r"[ \t]{0,200}"
# A quoted value up to its matching quote, or to the end of the line if cut off.
_QUOTED = rf"(?P<quote>{_QUOTE})(?:(?P<quoted>[^\n]*?)(?<!\\)(?P=quote)|(?P<unclosed>[^\n]*))"
# An unquoted value. A separator ends it only when another field or a space
# follows, so "a,b" is one value but "a&user=bob" is not.
_VALUE_END = rf"{_QUOTE}(?:[\s,;&}}\])]|$)|[,;&](?:\s|$|(?:{_QUOTE})?[\w.-]{{1,100}}(?:{_QUOTE})?{_SPACES}[:=])"
_BARE = rf"(?:(?:bearer|basic)[ \t]+)?(?:(?!{_VALUE_END})\S)+"
# The indented lines of a YAML block ("|" or ">") value.
_BLOCK = r"[|>][+-]?[ \t]*\n(?P<indent>[ \t]+)[^\n]*(?:\n(?:(?P=indent)[^\n]*|[ \t]*(?=\n)))*"

# First words that mean "key: value" is an error message, not a credential.
_PROSE = frozenset(
    "a an and are authentication authorization bad can cannot cluster connection context could denied dial "
    "does empty error expired failed false for forbidden has have http https in incorrect invalid is it "
    "malformed missing mismatch must no none not null object open permission rejected request required revoked "
    "should signature the timeout true unable unauthorized undefined unexpected unknown unset unsupported was wrong"
    .split()
)
# Kubernetes fields that point at a Secret or configure a token. Which Secret
# a pod uses is often the diagnosis.
_REFERENCE_KEYS = frozenset({"secretname", "secretref", "secretkeyref", "tokenexpirationseconds"})

_PLAIN_PATTERNS: "list[tuple[re.Pattern[str], str]]" = [
    # PEM private keys: complete, cut off after the start, or cut off before the end.
    (
        re.compile(
            r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----"
            r"(?:.{0,20000}?-----END [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----|(?:(?:\s|\\n){1,200}[A-Za-z0-9+/=]{16,})*)",
            re.S,
        ),
        REDACTED,
    ),
    (
        re.compile(r"^(?:[ \t]*[A-Za-z0-9+/=]+[ \t]*\r?\n){0,200}[^\n]*?-----END [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----", re.M),
        REDACTED,
    ),
    # Credentials embedded in URLs: scheme://user:password@host. Not
    # host:port/path@..., and not image digests.
    (
        re.compile(r"(://[^\s:/@]{0,200}:)(?!\d{1,5}/)(?:[^\s@]|@(?=[^\s/@,]{0,200}@)){1,500}(@)(?!sha256:)"),
        r"\1" + REDACTED + r"\2",
    ),
    # Authorization headers / bearer tokens.
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + REDACTED),
    # JSON Web Tokens.
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"), REDACTED),
    # Well-known key formats.
    (re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), REDACTED),  # AWS access key id
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), REDACTED),  # GitHub tokens
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), REDACTED),  # Slack tokens
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), REDACTED),  # OpenAI/Anthropic-style keys
    # `kubectl describe configmap`: the key, a ---- rule, then the value.
    (re.compile(rf"(?i)({_SECRET_KEY}:{_SPACES}\n----\n).+?(?=\n\n|\Z)", re.S), r"\1" + REDACTED),
]

# Container env entries: the secret-looking name and its value are separate fields.
_ENV_ENTRY = re.compile(
    rf"(?i)(?P<key>\bname(?:{_QUOTE})?{_SPACES}:{_SPACES}(?:{_QUOTE})?[a-z0-9_.-]{{0,100}}?{_SECRET_KEY}(?:{_QUOTE})?"
    rf"(?:\s{{0,200}},)?\s{{0,200}}(?:{_QUOTE})?value(?:{_QUOTE})?{_SPACES}:{_SPACES})(?:{_BLOCK}|{_QUOTED}|[^\s][^\n]*)"
)
# key=value, key: value and key => value, in env dumps, YAML, JSON and logs.
_KEY_VALUE = re.compile(
    rf"(?i)(?P<key>(?P<name>{_SECRET_KEY})(?:{_QUOTE})?{_SPACES}(?P<separator>:=|=>|=|:){_SPACES})"
    rf"(?:{_BLOCK}|{_QUOTED}|(?P<bare>(?![{{\[]){_BARE}))"
)


def _hide_value(match: "re.Match[str]") -> str:
    quote = match["quote"] or ""
    closing = quote if match["quoted"] is not None else ""
    return f"{match['key']}{quote}{REDACTED}{closing}"


def _hide_unless_harmless(match: "re.Match[str]") -> str:
    if match["name"].lower() in _REFERENCE_KEYS or match["quoted"] == "":
        return match[0]
    if match["separator"] == ":":
        value = match["bare"] or match["quoted"] or ""
        # "<set to the key 'x' in secret 'y'>" is how describe shows a reference.
        if value.lower().rstrip(".,:;!") in _PROSE or value in ("<set", "<nil>", "<none>", "<unset>"):
            return match[0]
    return _hide_value(match)


def redact(text: str) -> str:
    """Return `text` with likely secrets replaced by [REDACTED]."""
    if not text:
        return text
    for pattern, replacement in _PLAIN_PATTERNS:
        text = pattern.sub(replacement, text)
    text = _ENV_ENTRY.sub(_hide_value, text)
    return _KEY_VALUE.sub(_hide_unless_harmless, text)
