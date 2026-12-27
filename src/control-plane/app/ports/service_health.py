"""Service probe port: ask one platform service whether it works."""

from __future__ import annotations

from collections.abc import Callable


class ServiceNotReadyError(Exception):
    """The service answered, but says it cannot do its work."""


# Returns when the service works. Raises ServiceNotReadyError, or any other error when it does not answer.
Probe = Callable[[], None]
