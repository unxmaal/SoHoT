#!/usr/bin/env bash
# Pass when get_user is gone from every .py file, fetch_user is defined, and tests pass.
if grep -rn get_user --include='*.py' .; then
    echo "get_user still present"
    exit 1
fi
grep -q '^def fetch_user' users.py || { echo "fetch_user not defined in users.py"; exit 1; }
PYTHONPATH="$PWD" "$PYTHON" -m pytest -q -p no:cacheprovider tests
