"""The rules that every source of a secret keeps. Their tests use only SecretSource.

Only the preparation knows that the source is a command. The last test is about the
command alone.
"""

import logging
import traceback

import pytest

from commiteam.orchestrator.secret_store import SecretSource
from commiteam.orchestrator.token_command import TokenCommand
from commiteam.runner.process import RunError

TOKEN = "fake-token-for-tests"
BAD_COMMANDS = {
    "fails": ["sh", "-c", f"echo {TOKEN}; echo {TOKEN} >&2; exit 1"],
    "space": ["echo", f"{TOKEN} {TOKEN}"],
    "line-break": ["echo", f"{TOKEN}\n{TOKEN}"],
    "empty": ["true"],
    "missing": ["no-such-command", TOKEN],
}


@pytest.fixture
def good() -> SecretSource:
    return TokenCommand(["echo", TOKEN])


@pytest.fixture(params=list(BAD_COMMANDS))
def bad(request: pytest.FixtureRequest) -> SecretSource:
    return TokenCommand(BAD_COMMANDS[request.param])


def test_good_source_gives_its_secret(good: SecretSource) -> None:
    assert good.read() == TOKEN


def test_bad_source_is_an_error_that_does_not_show_its_output(
    bad: SecretSource,
) -> None:
    with pytest.raises(RunError, match="cannot read the git host token") as caught:
        bad.read()
    assert TOKEN not in str(caught.value)
    # An error that is chained to this one can hold the output, too.
    assert TOKEN not in "".join(traceback.format_exception(caught.value))


def test_good_source_does_not_log_the_secret(
    good: SecretSource, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.NOTSET)
    good.read()
    assert TOKEN not in caplog.text


def test_bad_source_does_not_log_the_secret(
    bad: SecretSource, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.NOTSET)
    with pytest.raises(RunError):
        bad.read()
    assert TOKEN not in caplog.text


@pytest.mark.parametrize(
    ("command", "problem"),
    [
        ("false", "failed, run it by hand"),
        ("true", "printed nothing or not a token"),
    ],
)
def test_token_command_error_texts(command: str, problem: str) -> None:
    with pytest.raises(RunError) as caught:
        TokenCommand([command]).read()
    assert str(caught.value) == f"cannot read the git host token: {command} {problem}"
