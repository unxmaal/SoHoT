"""Functions an API layer would expose."""

from users import get_user


def user_summary(user_id):
    user = get_user(user_id)
    state = "active" if user["active"] else "inactive"
    return f"{user['name']} ({state})"


def user_name(user_id):
    return get_user(user_id)["name"]
