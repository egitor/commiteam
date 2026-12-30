"""The token of the git host from the command in the configuration."""

import re

from commiteam.runner.process import RunError, call


class TokenCommand:
    """A source of a secret: a command on the host that prints it."""

    def __init__(self, command: list[str]) -> None:
        self._command = command

    def read(self) -> str:
        """Run the command and return the token it prints."""
        try:
            token = call(*self._command).strip()
        except RunError, OSError:
            # The original error can show the output of the command.
            raise RunError(
                f"cannot read the git host token: {self._command[0]} failed, "
                "run it by hand"
            ) from None
        if not re.fullmatch(r"[!-~]+", token):
            raise RunError(
                f"cannot read the git host token: {self._command[0]} "
                "printed nothing or not a token"
            )
        return token
