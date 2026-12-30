"""Command line entry: print a user's summary."""

import sys

import api
from users import fetch_user


def main(argv):
    user_id = int(argv[0])
    try:
        fetch_user(user_id)
    except KeyError:
        print(f"no such user: {user_id}")
        return 1
    print(api.user_summary(user_id))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
