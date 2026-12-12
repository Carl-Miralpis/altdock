"""Exception hierarchy for altdock."""


class AltDockError(Exception):
    """Base class for every error raised on purpose by altdock."""


class UnsupportedPlatformError(AltDockError):
    """A feature needs a platform that is not available (e.g. DPAPI off Windows)."""


class ProtectionError(AltDockError):
    """The low-level data protector failed to encrypt or decrypt."""


class VaultError(AltDockError):
    """A vault blob was malformed, empty, or could not be decrypted."""


class ValidationError(AltDockError):
    """User-supplied input was rejected."""


class AccountNotFoundError(AltDockError):
    """No account exists with the requested id."""


class DuplicateAccountError(AltDockError):
    """An account with that username already exists."""


class GroupNotFoundError(AltDockError):
    """No group exists with the requested id."""


class DuplicateGroupError(AltDockError):
    """A group with that name already exists."""


class WebSocketError(AltDockError):
    """The local WebSocket connection failed or misbehaved."""


class CdpError(AltDockError):
    """The browser's DevTools endpoint returned an error or was unreachable."""


class BrowserNotFoundError(AltDockError):
    """No supported browser (Edge or Chrome) could be found."""


class BrowserError(AltDockError):
    """The login browser failed to start or stopped unexpectedly."""


class LoginCancelled(AltDockError):
    """The browser was closed before a login finished."""


class LoginTimeout(AltDockError):
    """No login was completed before the time limit."""


class RobloxApiError(AltDockError):
    """Roblox returned an unexpected response."""


class InvalidSessionError(RobloxApiError):
    """Roblox rejected the session cookie (expired, logged out, or invalid)."""


class LaunchError(AltDockError):
    """Roblox could not be started."""


class MultiInstanceBlockedError(AltDockError):
    """Another Roblox client owns the singleton mutex, so extra clients can't be started."""


class ProcessError(AltDockError):
    """The list of running processes could not be read."""


class HookError(AltDockError):
    """The low-level hook failed to register or intercept input."""
