"""Run a host command and turn a failure into one error type."""

import os
import subprocess


class RunError(Exception):
    """The run cannot go on. The message is for a person."""


def call(
    *command: str,
    timeout_s: float = 300,
    env: dict[str, str] | None = None,
    unset: tuple[str, ...] = (),
) -> str:
    """Return stdout. Raise RunError if the command fails, hangs or cannot start.

    env is added to the environment of the host. It can hold a secret, so an error
    message does not show its values. The command does not get the variables of the host
    that unset names.
    """
    return _text(_run(command, timeout_s, env or {}, unset).stdout)


def call_bytes(*command: str, timeout_s: float = 300) -> bytes:
    """Like call(), but return stdout as it is: not decoded, the same line ends."""
    return _run(command, timeout_s, {}, ()).stdout


def _run(
    command: tuple[str, ...],
    timeout_s: float,
    env: dict[str, str],
    unset: tuple[str, ...],
) -> subprocess.CompletedProcess[bytes]:
    try:
        done = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout_s,
            env={k: v for k, v in (os.environ | env).items() if k not in unset},
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RunError(f"{command[0]} did not finish in {timeout_s} s") from error
    except OSError as error:
        raise RunError(f"cannot start {command[0]}: {error}") from error
    if done.returncode != 0:
        raise RunError(
            f"{_hide(' '.join(command), env)[:300]}: exit code {done.returncode}\n"
            f"{_hide(_text(done.stderr), env).strip()[-2000:]}"
        )
    return done


def _text(data: bytes) -> str:
    # The same as the text mode of subprocess: UTF-8, and "\n" for every line end.
    return data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def _hide(text: str, env: dict[str, str]) -> str:
    # A real secret is longer. To hide a value like "0" would damage the message.
    values = [value for value in env.values() if len(value) >= 8]
    # The longest first: one value can be a part of another.
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, "***")
    return text
