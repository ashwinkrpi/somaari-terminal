import pytest

from somaari_terminal.redact import MASK, has_secret, redact_text

# All "secrets" below are fake, shaped like the real formats.
RANDOM_KEY = "Q7vX2mK9pL4rT8wZ3nB6cF1hJ5sD0gYa"


@pytest.mark.parametrize(
    "text, secret",
    [
        ("export ANTHROPIC_API_KEY=sk-ant-api03-AbCdEfGhIjKlMnOpQrSt", "sk-ant-api03"),
        ("key is sk-or-v1-0123456789abcdef0123", "sk-or-v1-0123"),
        ("git clone with ghp_ABCDEFGHIJKLMNOPQRSTuvwxyz012345", "ghp_ABCDEF"),
        ("pat github_pat_11ABCDEFG0123456789_abcdefghijk", "github_pat_11"),
        ("GROQ gsk_abcdefghijklmnopqrstuvwx1234", "gsk_abcdef"),
        ("maps AIzaSyA1234567890abcdefghijklmnopqrstu", "AIzaSyA123"),
        ("slack xoxb-123456789012-abcdefghijkl", "xoxb-1234"),
    ],
)
def test_known_prefixes(text, secret):
    out = redact_text(text)
    assert secret not in out
    assert MASK in out


@pytest.mark.parametrize(
    "text, expected",
    [
        ("export TYPESAFE_API_KEY=abc123", "export TYPESAFE_API_KEY=[REDACTED]"),
        ("DB_PASSWORD=hunter2 ./run", "DB_PASSWORD=[REDACTED] ./run"),
        ("MY_TOKEN='a b c'", "MY_TOKEN='[REDACTED]'"),
        ('CLIENT_SECRET="xyz"', 'CLIENT_SECRET="[REDACTED]"'),
        ("SMTP_PASS=letmein", "SMTP_PASS=[REDACTED]"),
        ("api_key = foo", "api_key = [REDACTED]"),
        (
            "curl 'https://x.test/?q=1&api_key=abc&v=2'",
            "curl 'https://x.test/?q=1&api_key=[REDACTED]&v=2'",
        ),
        ("tool --password=hunter2", "tool --password=[REDACTED]"),
        ("tool --password hunter2 --verbose", "tool --password [REDACTED] --verbose"),
        ("tool --api-key abc123", "tool --api-key [REDACTED]"),
        ('{"api_key": "abc", "n": 1}', '{"api_key": "[REDACTED]", "n": 1}'),
        ("password: hunter2", "password: [REDACTED]"),
    ],
)
def test_assignments_and_flags(text, expected):
    assert redact_text(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("mysql -u root -pS3cret! mydb", f"mysql -u root -p{MASK} mydb"),
        ("mysqldump -proot db > x.sql", f"mysqldump -p{MASK} db > x.sql"),
        ("mariadb -h h -u u -pabc", f"mariadb -h h -u u -p{MASK}"),
        ("sshpass -p hunter2 ssh pi@host", f"sshpass -p {MASK} ssh pi@host"),
        ("sshpass -phunter2 ssh pi@host", f"sshpass -p{MASK} ssh pi@host"),
    ],
)
def test_dash_p_passwords(text, expected):
    assert redact_text(text) == expected


def test_mysql_masking_stops_at_pipe():
    assert redact_text("mysql -pabc db | grep -pfoo") == f"mysql -p{MASK} db | grep -pfoo"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Authorization: Bearer abc.def-123_456", f"Authorization: Bearer {MASK}"),
        ("-H 'Authorization: Basic dXNlcjpwYXNz'", f"-H 'Authorization: Basic {MASK}'"),
        ("header bearer eyJhbGciOiJIUzI1NiJ9", f"header bearer {MASK}"),
    ],
)
def test_auth_headers(text, expected):
    assert redact_text(text) == expected


def test_jwt():
    jwt = (
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0"
        ".dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    )
    assert redact_text(f"token {jwt} end") == f"token {MASK} end"


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "git clone https://pi:hunter2@example.com/r.git",
            f"git clone https://pi:{MASK}@example.com/r.git",
        ),
        ("postgres://app:s3cr3t@db:5432/x", f"postgres://app:{MASK}@db:5432/x"),
    ],
)
def test_url_credentials(text, expected):
    assert redact_text(text) == expected


def test_high_entropy_string():
    assert redact_text(f"value {RANDOM_KEY} done") == f"value {MASK} done"


def test_high_entropy_base64_chunk():
    assert MASK in redact_text("secret: c2VjcmV0S2V5VmFsdWU5ODc2NTQzMjEwQUJDREVG")


def test_multiple_secrets_in_one_line():
    out = redact_text("A_TOKEN=x1 https://u:p@h.test sk-ant-0123456789abcdefghij")
    assert out == f"A_TOKEN={MASK} https://u:{MASK}@h.test {MASK}"


def test_idempotent():
    once = redact_text("export API_KEY=abc and Bearer abcdefgh12345678")
    assert redact_text(once) == once


# --- things that must NOT be touched ---------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "",
        "ls -la /home/pi/code/ai-projects/somaari-terminal/src/somaari_terminal",
        "/usr/share/ollama/.ollama/models/manifests/registry.ollama.ai",
        "cd ~/Documents/Projects/MyVeryLongProjectDirectoryName2024",
        "mkdir -p build/output && cp -pr src dst",
        "ssh -p 2222 pi@raspberrypi5",
        "ssh -p2222 pi@raspberrypi5",
        "git log --oneline  c079622a1b2c3d4e5f60718293a4b5c6d7e8f901",
        "sha256sum: 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        "id 550e8400-e29b-41d4-a716-446655440000",
        "PySide6_Essentials-6.8.0.2-cp39-abi3-manylinux_2_31_aarch64.whl",
        "test_config_overlay_merges_nested_sections PASSED",
        "Tests pass: 12, failed: 0",
        "export PATH=/usr/local/bin:$PATH",
        "sort -k 2 file.txt",
        "https://example.com/path?q=hello&page=2",
        "user@host:~$ echo hello",
        "the task-management-tool works",
        "Password for 'https://github.com':",
        "sudo apt install python3-venv",
        "SomeLongCamelCaseIdentifierName",
        "ollama pull qwen2.5-coder:3b",
    ],
)
def test_benign_text_unchanged(text):
    assert redact_text(text) == text


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "gh secret set X --body https://api.cloudflare.com/client/v4/pages/webhooks/"
            "deploy_hooks/ae2e4265-67e8-4532-a462-e5567530fa0c",
            "gh secret set X --body https://api.cloudflare.com/client/v4/pages/webhooks/" + MASK,
        ),
        (
            'curl -d @m.json "https://hooks.slack.com/services/T000/B000/XyZ123abc"',
            f'curl -d @m.json "https://hooks.slack.com/{MASK}"',
        ),
        (
            "curl https://discord.com/api/webhooks/123456/AbC-dEf_123",
            f"curl https://discord.com/api/webhooks/{MASK}",
        ),
        (
            "curl http://localhost:5678/webhook-test/1b2c3d4e-0000-1111-2222-333344445555",
            f"curl http://localhost:5678/webhook-test/{MASK}",
        ),
        (
            "wget 'https://b.s3.amazonaws.com/f.tgz?X-Amz-Date=1&X-Amz-Signature=abc123def'",
            f"wget 'https://b.s3.amazonaws.com/f.tgz?X-Amz-Date=1&X-Amz-Signature={MASK}'",
        ),
        (
            "https://acct.blob.core.windows.net/c/f?sv=2022&sig=AbC%2Bd",
            f"https://acct.blob.core.windows.net/c/f?sv=2022&sig={MASK}",
        ),
    ],
)
def test_webhook_and_signed_urls(text, expected):
    assert redact_text(text) == expected
    assert has_secret(text)


@pytest.mark.parametrize(
    "text",
    [
        "ls .git/hooks/pre-commit",
        "git clone https://github.com/someone/repo",
        "open https://example.com/hooks",
        "docker run 3f2a9c1e-1111-2222-3333-444455556666",
        "",
    ],
)
def test_no_false_positive_secret(text):
    assert not has_secret(text)
