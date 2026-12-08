"""Who is calling the API.

The app is single-user and has no login: every caller is the local user, so
the backend must only be reachable from its own machine (see ALLOWED_HOSTS
and the port bindings in docker-compose.yml).

Jobs, progress and history are still stored per user id. To add a login,
make `get_current_user` verify the request and return that user.
"""

from dataclasses import dataclass

LOCAL_USER_ID = "local"


@dataclass(frozen=True)
class AuthUser:
    """The caller of an API request."""

    id: str


def get_current_user() -> AuthUser:
    """FastAPI dependency: the caller."""
    return AuthUser(id=LOCAL_USER_ID)
