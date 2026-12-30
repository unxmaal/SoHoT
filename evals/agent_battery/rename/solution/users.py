"""A tiny in-memory user directory."""

USERS = {
    1: {"id": 1, "name": "ada", "active": True},
    2: {"id": 2, "name": "grace", "active": True},
    3: {"id": 3, "name": "alan", "active": False},
}


def fetch_user(user_id):
    """Return the user record for user_id, or raise KeyError."""
    return USERS[user_id]


def count_users():
    return len(USERS)
