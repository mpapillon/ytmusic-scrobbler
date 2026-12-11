from enum import Enum


class FailureType(Enum):
    def __new__(cls, label: str, exit_code: int):
        obj = object.__new__(cls)
        obj._value_ = label
        return obj

    def __init__(self, label: str, exit_code: int):
        self.exit_code = exit_code

    AUTH = ("AUTH", 77)  # EX_NOPERM
    NETWORK = ("NETWORK", 75)  # EX_TEMPFAIL
    TEMPORARY = ("TEMPORARY", 75)  # EX_TEMPFAIL
    CONFIG = ("CONFIG", 78)  # EX_CONFIG
    UNKNOWN = ("UNKNOWN", 70)  # EX_SOFTWARE


class ScrobblerError(Exception):
    """Base class for all errors raised by this project."""

    failure_type: FailureType = FailureType.UNKNOWN

    def __init__(self, message: str = ""):
        super().__init__(message)


class AuthError(ScrobblerError):
    """Credentials are missing, expired, or invalid."""

    failure_type: FailureType = FailureType.AUTH


class YTMusicAuthError(AuthError):
    """YouTube Music credentials are missing, expired, or invalid."""


class YTMusicFetchError(ScrobblerError):
    """Failed to fetch or parse the YouTube Music history page."""

    failure_type: FailureType = FailureType.NETWORK


class LastFmError(ScrobblerError):
    """The Last.fm API returned an error."""

    failure_type: FailureType = FailureType.TEMPORARY

    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
    ):
        super().__init__(message)
        self.code = code


class LastFmAuthError(AuthError):
    """Last.fm credentials are missing, expired, or invalid."""

    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
    ):
        super().__init__(message)
        self.code = code


class PendingListensError(ScrobblerError):
    """Listens are still waiting in a retry queue."""

    failure_type: FailureType = FailureType.TEMPORARY


class ConfigError(ScrobblerError):
    """Missing or invalid configuration (env vars, cookie, etc.)."""

    failure_type: FailureType = FailureType.CONFIG


# ListenBrainz


class ListenBrainzError(ScrobblerError):
    """The ListenBrainz API returned an error."""

    failure_type: FailureType = FailureType.TEMPORARY

    def __init__(self, message: str = "", *, client_name: str):
        super().__init__(message)
        self.client_name = client_name


class ListenBrainzAuthError(AuthError):
    """ListenBrainz token is missing, expired, or invalid."""

    def __init__(self, message: str = "", *, client_name: str):
        super().__init__(message)
        self.client_name = client_name
