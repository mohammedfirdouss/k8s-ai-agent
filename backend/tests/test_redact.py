import string
import time

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from app.ai.tools import run_tool
from app.kubernetes.inspectors import collect_logs
from app.kubernetes.kubectl import KubectlResult
from app.kubernetes.redact import REDACTED, redact

PEM = "-----BEGIN RSA PRIVATE KEY-----\nMIIabcdefghijklmnop\nQRSTUVWXYZabcdefgh\nc2hvcnQ=\n-----END RSA PRIVATE KEY-----"


def test_redacts_url_credentials():
    out = redact("connecting to postgres://app:hunter2@db:5432/orders")
    assert "hunter2" not in out
    assert "postgres://app:" in out and "@db:5432/orders" in out


def test_redacts_secret_env_assignments():
    out = redact("DB_PASSWORD=s3cr3t API_KEY=abc123 LOG_LEVEL=debug")
    assert "s3cr3t" not in out and "abc123" not in out
    assert "LOG_LEVEL=debug" in out


def test_redacts_tokens_and_keys():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.c2lnbmF0dXJlLXZhbHVl"
    for secret in (
        f"Authorization: Bearer {jwt}",
        jwt,
        "aws key AKIAABCDEFGHIJKLMNOP",
        "token ghp_" + "a" * 36,
        "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----",
    ):
        assert REDACTED in redact(secret), secret


# Each template is a place a credential shows up in logs, events or kubectl output.
BARE_TEMPLATES = [
    "db password: {}",
    "DB_PASSWORD={}",
    "DB_PASS={} LOG_LEVEL=debug",
    "      DB_PASSWORD:  {}",  # kubectl describe pod
    "x-auth-token: Bearer {}",
    "GET /login?token={}&user=bob",
    "Server=db;Password={};Database=orders",
    "redis://:{}@cache:6379",
    "postgres://app:{}@db:5432/orders",
    "    - name: DB_PASSWORD\n      value: {}\n    - name: LOG_LEVEL",  # kubectl get -o yaml
    "password:\n----\n{}\n\nlog_level:\n----\ndebug",  # kubectl describe configmap
    "  password: |-\n    first line\n    {}\n  log_level: debug",
]
QUOTED_TEMPLATES = [
    '{{"password": "{}"}}',
    "{{'password': '{}', 'user': 'bob'}}",
    'PASSWORD="{}"',
    'password => "{}"',
    r'{{"msg": "{{\"password\":\"{}\"}}"}}',  # JSON logged inside JSON
    '{{"env":[{{"name":"DB_PASSWORD","value":"{}"}}]}}',  # last-applied-configuration
    '    - name: DB_PASSWORD\n      value: "{}"',
]

# The Z..Z frame makes the value distinctive, so finding any part of it in the
# output is a real leak rather than a coincidence with the template.
bare_secrets = st.text(string.ascii_letters + string.digits + "!#$%*+-./?^_~", max_size=30).map(lambda s: f"Zq{s}qZ")
quoted_secrets = st.text(string.ascii_letters + string.digits + " !#$%&*+,-./:;=?@^_~{}[]", max_size=30).map(
    lambda s: f"Zq{s}qZ"
)


def _assert_gone(text: str, secret: str) -> None:
    out = redact(text)
    assert "Zq" not in out and "qZ" not in out, f"{text!r} -> {out!r}"
    assert REDACTED in out
    assert redact(out) == out, "redacting twice must change nothing"


@pytest.mark.parametrize("template", BARE_TEMPLATES)
@given(secret=bare_secrets)
@example(secret="Zq/qZ")
def test_bare_secret_never_survives(template, secret):
    _assert_gone(template.format(secret), secret)


@pytest.mark.parametrize("template", QUOTED_TEMPLATES)
@given(secret=quoted_secrets)
@example(secret="Zqtwo wordsqZ")
def test_quoted_secret_never_survives(template, secret):
    _assert_gone(template.format(secret), secret)


# Fragments the patterns react to, joined in any order.
fragments = st.lists(
    st.sampled_from([*"ab1 \n\"'\\:=@/,;&|>-[]{}", "password", "token", "bearer ", "name: ", "value: ", "://", "----\n", PEM]),
    max_size=40,
).map("".join)


@given(text=fragments)
def test_redaction_is_idempotent(text):
    once = redact(text)
    assert redact(once) == once


@pytest.mark.parametrize(
    "start, repeated",
    [
        ("", "token"),
        ("", "a.b-"),
        ("", "\\"),
        ("", "://a:"),
        ("", "abcd\n"),
        ("", "-----BEGIN PRIVATE KEY-----"),
        ("", "name: token "),
        ("name: token", " "),
        ("name: token", "\n"),
        ("password=", "\\"),
        ("://a:", "b@"),
    ],
)
def test_hostile_logs_cannot_stall_redaction(start, repeated):
    """About a second at worst when linear; minutes when a pattern goes quadratic."""
    text = start + repeated * (200_000 // len(repeated))
    started = time.perf_counter()
    redact(text)
    assert time.perf_counter() - started < 10


def test_short_and_wordlike_passwords_are_redacted():
    for line in ("password: hunter2", '{"password":"abc"}', "password: letmein", "postgres://app:p@ss@db/x", "PASSWORD=ab,cd"):
        out = redact(line)
        assert not any(part in out for part in ("hunter2", "abc", "letmein", "ss@", "cd")), out


def test_keeps_the_rest_of_the_line():
    assert redact("GET /login?token=abc&user=bob") == f"GET /login?token={REDACTED}&user=bob"
    assert redact("Server=db;Password=abc;Database=orders") == f"Server=db;Password={REDACTED};Database=orders"
    assert redact('{"password":"abc","host":"db"}') == f'{{"password":"{REDACTED}","host":"db"}}'


def test_keeps_diagnostic_prose():
    for line in (
        "Error: missing DATABASE_URL environment variable",
        "error: unauthorized: invalid credentials",
        "token: expired",
        "invalid password: must be at least 8 characters",
        "failed to fetch token: connection refused",
        "Back-off pulling image nginx:does-not-exist",
        'MountVolume.SetUp failed for volume "creds" : secret "db-creds" not found',
        "couldn't find key password in Secret default/db-creds",
        "expected -----BEGIN PRIVATE KEY----- in /certs/tls.key: no such file",
        "GET http://api:8080/users?email=bob@example.com returned 500",
        "docker-pullable://localhost:5000/app@sha256:0123abcd",
    ):
        out = redact(line)
        if "BEGIN" in line:
            assert out.endswith("in /certs/tls.key: no such file")
        else:
            assert out == line


def test_keeps_kubernetes_secret_references():
    """Which Secret a pod points at is often the diagnosis; only values are secret."""
    for text in (
        "      DB_PASSWORD:  <set to the key 'password' in secret 'db-creds'>  Optional: false",
        "        - name: DB_PASSWORD\n          valueFrom:\n            secretKeyRef:\n              key: password\n              name: db-creds",
        "  - name: creds\n    secret:\n      defaultMode: 420\n      secretName: production-db-creds",
        '{"volumes":[{"name":"creds","secret":{"secretName":"db-creds"}}]}',
        "  automountServiceAccountToken: false",
        "    TokenExpirationSeconds:  3607",
        "imagePullSecrets:\n- name: registry-creds",
    ):
        assert redact(text) == text


class FakeKubectl:
    def __init__(self, stdout: str):
        self.stdout = stdout

    def run(self, args):
        return KubectlResult(success=True, stdout=self.stdout, command=args)


@pytest.mark.parametrize(
    "log",
    [
        f"loading key\n{PEM}\nbye",
        # `kubectl logs --tail` can start or stop in the middle of a key.
        PEM.split("\n", 1)[1] + "\nbye",
        "loading key\n" + PEM.rsplit("\n", 2)[0],
    ],
)
def test_private_key_in_logs_is_removed_across_lines(log):
    """Goes through the log collector, which works line by line."""
    logs = collect_logs(FakeKubectl(log), [{"name": "app", "namespace": "demo"}])
    text = "\n".join(logs["logs"]["demo/app"]["lines"])
    assert REDACTED in text
    assert "MIIabc" not in text and "QRSTUV" not in text and "c2hvcnQ" not in text


def test_plaintext_env_in_agent_yaml_is_removed():
    output, command = run_tool(
        FakeKubectl("env:\n- name: DB_PASSWORD\n  value: correct horse battery\n- name: MODE\n  value: prod"),
        "get_yaml",
        '{"kind": "pod", "name": "app", "namespace": "demo"}',
    )
    assert command is not None
    assert "horse" not in output and "value: prod" in output
