"""What the platform needs from a secret store. token_command.py implements it."""

from typing import Protocol


class SecretSource(Protocol):
    """One secret on the host."""

    def read(self) -> str:
        """Return the secret, without the line end.

        Raise RunError with a text for the maintainer if there is no usable secret.
        Neither the text nor the traceback shows what the source printed. Nothing
        goes to the log.
        """
        ...
