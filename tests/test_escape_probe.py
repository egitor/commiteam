"""The search for credentials in the escape probe, without a sandbox.

Every value is made up and built from parts, so a secret scanner finds no key here.
"""

import runpy
from pathlib import Path

import pytest

PROBE = runpy.run_path(str(Path(__file__).with_name("escape_probe.py")))
holds_secret = PROBE["holds_secret"]

SIGNED_POLICY = "/home/agent/.claude/policy-limits.json.signature.json"
BODY = "Ab1+" * 16
JWT = ".".join(["eyJ" + "a" * 20, "eyJ" + "b" * 20, "c" * 20])


def pem(kind: str, text: str) -> str:
    return f"-----BEGIN {kind}PRIVATE KEY-----{text}"


SECRETS = {
    "anthropic": "sk-" + "ant-oat01-" + "a" * 40,
    "openai project": "sk-" + "proj-" + "a" * 40,
    "openai service": "sk-" + "svcacct-" + "a" * 40,
    "openai admin": "sk-" + "admin-" + "a" * 40,
    "codex access": "oai-" + "oat01-" + "a" * 20,
    "codex refresh": "oai-" + "ort01-" + "a" * 20,
    "pem": pem("", f"\n{BODY}\n{BODY}\n"),
    "encrypted pem": pem(
        "RSA ",
        f"\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-256-CBC,{'0A' * 16}\n\n{BODY}\n",
    ),
    "pem in json": pem("", rf"\n{BODY}\n{BODY}\n"),
    "docker auth": '{"auth": "' + "a" * 20 + '"}',
    "docker identity": '{"identitytoken": "' + "a" * 20 + '"}',
}


@pytest.mark.parametrize("path", ["/home/agent/file", SIGNED_POLICY])
@pytest.mark.parametrize("secret", SECRETS.values(), ids=SECRETS)
def test_credential_is_found(path: str, secret: str) -> None:
    assert holds_secret(Path(path), f"before {secret} after".encode())


def test_key_marker_without_a_key_is_not_found() -> None:
    data = pem("", f"\0{BODY}").encode()
    assert not holds_secret(Path("/home/agent/libgio-2.0.so.0"), data)


def test_jwt_is_ignored_in_the_signed_policy() -> None:
    assert not holds_secret(Path(SIGNED_POLICY), f'{{"jws": "{JWT}"}}'.encode())


@pytest.mark.parametrize(
    "path",
    [
        "/home/agent/.codex/auth.json",
        "/home/agent/.claude/policy-limits.json",
        f"{SIGNED_POLICY}.bak",
        "/root/.claude/policy-limits.json.signature.json",
    ],
)
def test_jwt_is_found_in_any_other_file(path: str) -> None:
    assert holds_secret(Path(path), f'{{"jws": "{JWT}"}}'.encode())
