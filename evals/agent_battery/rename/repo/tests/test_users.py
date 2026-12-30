import pytest

import api
import cli
from users import get_user


def test_get_user_returns_record():
    assert get_user(1)["name"] == "ada"


def test_missing_user_raises():
    with pytest.raises(KeyError):
        get_user(99)


def test_summary_marks_inactive():
    assert api.user_summary(3) == "alan (inactive)"


def test_name_goes_through_the_lookup():
    assert api.user_name(2) == "grace"


def test_cli_reports_unknown(capsys):
    assert cli.main(["42"]) == 1
    assert "no such user" in capsys.readouterr().out
