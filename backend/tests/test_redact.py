import json
import string
import time

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from app.ai.tools import run_tool
from app.kubernetes.inspectors import collect_logs
from app.kubernetes.kubectl import KubectlResult
from app.kubernetes.redact import REDACTED, redact
from evals.recording import FIXTURE_DIR

PEM = "\n".join(
    ["-----BEGIN RSA PRIVATE KEY-----", "MIIabc" + "d" * 58, "QRSTUV" + "w" * 58, "c2hvcnQ=", "-----END RSA PRIVATE KEY-----"]
)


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
    "user=bob pass={}",
    "x" * 300 + "_password_" + "x" * 300 + "={}",
    "password:\n  {}\nmode: prod",
    "INFO using token:\n  {}",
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
def _framed(alphabet: str):
    return st.builds(
        lambda first, middle: f"{first}Zq{middle}qZ",
        st.sampled_from(["", *"{[(!$*-"]),
        st.text(string.ascii_letters + string.digits + alphabet, max_size=30),
    )


bare_secrets = _framed("!#$%*+-./?^_~(){}[]")
quoted_secrets = _framed(" !#$%&*+,-./:;=?@^_~(){}[]")


def _assert_gone(text: str, secret: str) -> None:
    out = redact(text)
    assert "Zq" not in out and "qZ" not in out, f"{text!r} -> {out!r}"
    assert REDACTED in out
    assert redact(out) == out, "redacting twice must change nothing"


@pytest.mark.parametrize("template", BARE_TEMPLATES)
@given(secret=bare_secrets)
@example(secret="Zq/qZ")
@example(secret="~}Zq")
@example(secret="[{Zq")
@example(secret="Zq" + "a" * 3000 + "qZ")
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


# Values a YAML or describe entry may hold that a word-by-word redactor leaves half of.
@pytest.mark.parametrize(
    "value",
    [
        "Zq correct horse qZ",
        "no more Zq secrets",  # starts like an error message
        "'it''s-Zq'",
        "'error: Zq'",
        '"say \\"Zq\\" twice"',
        "|\n{i}  first\n{i}  Zq",
        "|\n\n{i}  first\n\n{i}  Zq",
        ">2-\n{i}  first\n{i}  Zq",
        "'" + "long " * 20 + "\n{i}  Zq'",  # kubectl wraps long strings
        "long " * 20 + "\n{i}  Zq",
        '{{"user":"bob","pin":"Zq"}}',
    ],
)
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize(
    "template",
    ["data:\n  password: {}\n  mode: KEEP", "env:\n  - name: DB_PASSWORD\n    value: {}\n  - name: KEEP", "      DB_PASSWORD:  {}\n      MODE:  KEEP"],
)
def test_whole_yaml_value_is_removed(template, value, newline):
    indent = " " * max(len(line) - len(line.lstrip(" -")) for line in template.split("\n") if "{}" in line)
    out = redact(template.format(value.format(i=indent)).replace("\n", newline))
    for part in ("Zq", "qZ", "horse", "first", "long", "twice", "bob"):
        assert part not in out, out
    assert "KEEP" in out and REDACTED in out
    assert redact(out) == out


def test_configmap_value_with_blank_lines_is_removed():
    out = redact("password:\n----\nfirst\n\nZq: second\n\nmode:\n----\nKEEP\n\nBinaryData\n====\n")
    assert out == f"password:\n----\n{REDACTED}\n\nmode:\n----\nKEEP\n\nBinaryData\n====\n"


@pytest.mark.parametrize(
    "text",
    [
        "xoxb-Zq1234567890",
        "sk-Zq345678901234567890",
        "Authorization: Basic Zq345678",
        "upstream said bearer Zq345678",
        "Bearer pwdZq=abc",
        "X-Auth-Token: Basic Zq345678abcd==",
        "X-Auth-Token: Bearer Zq==",
        "token: Bearer Zq345678abcd== host=db",
        "Authorization: Basic\nDB_PASSWORD: correct Zq",
        'basic DB_PASSWORD="two Zq"',
        "basic DB_PASSWORD: Zq",
        "passphrase=Zq",
        "aws_access_key=Zq",
        "PRIVATE-KEY: Zq",
        "pwd=Zq",
        "dbPass=Zq",
        '{"passwords":["Zq","Zq"]}',
        "password := Zq",
        "x-eyJhbGciOi.eyJzdWIiOi.Zqsignature",
        "postgres://app:a@/Zq@db/x",
        "https://u:Zq@sha256:5000/x",
        "https://u:passwordZq=x@host",
    ],
)
def test_other_credential_formats(text):
    out = redact(text)
    assert "Zq" not in out and REDACTED in out, out
    assert redact(out) == out


@pytest.mark.parametrize("before, after", [("password => abc", "password => [REDACTED]"), ("token:=a", "token:=[REDACTED]")])
def test_separators_survive_a_second_pass(before, after):
    assert redact(before) == after
    assert redact(after) == after


@pytest.mark.parametrize(
    "start, repeated",
    [
        ("", "eyJ-"),
        ("", "token-"),
        ("token: a", " "),
        ("token:\n", " a\n"),
        ("", "eyJaaaaaa."),
        ("", "password:\n"),
        ("", "password:\n----\n"),
        ("", "password: |\n "),
        ("", "-----END PRIVATE KEY-----\n"),
        ("", "-----BEGIN PRIVATE KEY-----\nabcd\n"),
        ("password:", "\n"),
        ("", "://a:b@/"),
        ("", 'password="'),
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
    text = start + repeated * (200_000 // len(repeated)) + "X:X"
    started = time.perf_counter()
    redact(text)
    assert time.perf_counter() - started < 10


@pytest.mark.parametrize("level", ["token:\n", "token:\n{i} x\n", "token: b\n{i} at x\n"])
def test_deeply_nested_keys_cannot_stall_redaction(level):
    """Each level must not scan all the levels and blank lines below it again."""
    text = "".join(" " * k + level.format(i=" " * k) for k in range(800)) + "\n" * 400_000 + " " * 900 + "z"
    started = time.perf_counter()
    redact(text)
    assert time.perf_counter() - started < 5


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
        "failed to fetch token: timed out waiting for the server",
        "invalid token: EOF",
        "failed to verify token: x509: certificate signed by unknown authority",
        "token: invalid signature",
        "cannot read token:\n    at Auth.verify (auth.js:10)",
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
        "  imagePullSecret: registry-creds",
        "  existingSecret: db-creds",
        "  max_tokens: 4096",
        '{"spec":{"automountServiceAccountToken":false}}',
        '{"user":"bob","token":null}',
        '{"password":"","user":"bob"}',
    ):
        assert redact(text) == text


@pytest.mark.parametrize("name", ["token-service", "password-reset", "secret-sync"])
def test_secret_sounding_workload_names_lose_no_evidence(name):
    """Renaming a workload must not change what is redacted in real kubectl output."""
    workloads = ["payment-service", "orders-service", "analytics-worker", "busybox", "nginx"]
    checked = 0
    for path in FIXTURE_DIR.glob("*.json"):
        for output in json.loads(path.read_text()).values():
            if not isinstance(output, dict):
                continue
            for workload in workloads:
                if workload in output["stdout"]:
                    renamed = output["stdout"].replace(workload, name)
                    assert redact(renamed) == redact(output["stdout"]).replace(workload, name)
                    checked += 1
    assert checked > 100


@pytest.mark.parametrize(
    "text",
    [
        "JsonWebTokenError: secret or public key must be provided",
        "com.app.SecretNotFoundException: Secret db-creds not found in namespace prod",
        "MissingSecretError: DB_HOST env var is not set",
        "InvalidClientTokenId: Security token included in the request is invalid",
        "InvalidToken:\n    at f (a.js:1)\n    at g (b.js:2)",
        "Error in app: MissingSecretError: DB_HOST env var is not set",
        "error fetching token: status code 500",
        'Failed to pull image "registry.io/acme/token:does-not-exist"',
        'Failed to pull image "token-service:does-not-exist": not found',
        "Image: token-service:1.2.3",
        'Get "http://token-service:8080/health": dial tcp 10.0.0.1:8080: connect: connection refused',
        "GET http://secret-sync.prod.svc:8080/healthz returned 503",
        "GET http://token:8080/health returned 503",
        "dial token-service.prod:8080: refused",
    ],
)
def test_keeps_errors_and_images_with_secret_sounding_names(text):
    assert redact(text) == text


@pytest.mark.parametrize(
    "before, after",
    [
        # Neighbours of a secret in logs, YAML and describe output.
        ("token: abcdef host=db:5432 error=timeout", "token: [REDACTED] host=db:5432 error=timeout"),
        ("token: abc\n    at f (a.js:1)", "token: [REDACTED]\n    at f (a.js:1)"),
        ("  token: abc\n    at f (a.js:1)", "  token: [REDACTED]\n    at f (a.js:1)"),
        ('  "password": "abc",\n  "host": "db"', '  "password": "[REDACTED]",\n  "host": "db"'),
        ("tokens:\n- abc\n- def\nmode: prod", "tokens: [REDACTED]\nmode: prod"),
        ("expected -----BEGIN PRIVATE KEY----- first\nexiting", "expected [REDACTED] first\nexiting"),
        ("passwd:abc next", "passwd:[REDACTED] next"),
        # kubectl describe configmap, with and without blank lines between keys.
        ("password:\n----\na\n\n\nb\n\nEvents:  <none>\n", "password:\n----\n[REDACTED]\n\nEvents:  <none>\n"),
        ("password:\n----\nabc\nmode:\n----\nprod\nEvents:  <none>", "password:\n----\n[REDACTED]\nmode:\n----\nprod\nEvents:  <none>"),
        ("password:\n----\na\n\n\nBinaryData\n====\n", "password:\n----\n[REDACTED]\n\n\nBinaryData\n====\n"),
        # A port is not a password, but a password may start like one.
        ("postgres://app:42;a@db/x", "postgres://app:[REDACTED]@db/x"),
        ("postgres://app:2024)a@db/x", "postgres://app:[REDACTED]@db/x"),
        ('{"url":"http://api:80","by":"bob@example.com"}', '{"url":"http://api:80","by":"bob@example.com"}'),
    ],
)
def test_redacts_exactly_the_secret(before, after):
    assert redact(before) == after
    assert redact(after) == after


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
        "loading key\n" + PEM.rsplit("\n", 1)[0],
        "loading key\n" + PEM.rsplit("\n", 1)[0].replace("KEY-----\n", "KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,00\n\n"),
        # Every line carries a timestamp; newlines are escaped (twice).
        "\n".join("2026-12-08T10:00:00Z " + line for line in PEM.split("\n")[:-1]),
        "\n".join("2026-12-08T10:00:00Z " + line for line in PEM.split("\n")[1:]),
        "key=" + PEM.rsplit("\n", 1)[0].replace("\n", "\\n"),
        "key=" + PEM.rsplit("\n", 1)[0].replace("\n", "\\\\n"),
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
