"""Functions an API layer would expose."""

from users import fetch_user


def user_summary(user_id):
    user = fetch_user(user_id)
    state = "active" if user["active"] else "inactive"
    return f"{user['name']} ({state})"


def user_name(user_id):
    return fetch_user(user_id)["name"]
