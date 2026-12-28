"""A channel to the maintainer: a command on the host that gets the text on stdin."""

import subprocess

LIMIT_S = 30


class NotifyCommand:
    """A command of the maintainer. Its arguments and its output can have a secret, so
    nothing of them gets out."""

    def __init__(self, command: list[str], limit_s: float = LIMIT_S) -> None:
        self._command = command
        self._limit_s = limit_s

    def send(self, text: str) -> str | None:
        """Run the command with the text. Return None, or why it was not sent."""
        try:
            done = subprocess.run(
                self._command,
                input=text.encode(),
                # Not pipes: a process that the command leaves behind would keep
                # them open, and the loop would wait for it.
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=self._limit_s,
                check=False,
            )
        # The texts of these errors can have the command line, so they are not used.
        except subprocess.TimeoutExpired:
            return f"did not finish in {self._limit_s} s"
        except OSError, ValueError:
            return "cannot start"
        if done.returncode != 0:
            return f"exit code {done.returncode}"
        return None
