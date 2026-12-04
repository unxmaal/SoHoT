"""#2280: inside cases_held the case set is read once and each lane's cases filtered once; outside it every call reads afresh."""
import yaml

from evals import core
from harness import screen


def _root(tmp_path):
    for lane, cid in (("svg", "icon-gear"), ("svg", "logo-mark"), ("image", "fizz")):
        d = tmp_path / lane
        d.mkdir(exist_ok=True)
        (d / f"{cid}.yaml").write_text(yaml.safe_dump(
            {"id": cid, "modality": lane, "prompt": f"do {cid}"}), encoding="utf-8")
    return str(tmp_path)


def _count(monkeypatch):
    calls = []
    real = core.files

    def counted(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(core, "files", counted)
    return calls


def test_the_case_set_is_listed_once_inside_the_block_and_every_time_outside(tmp_path, monkeypatch):
    root = _root(tmp_path)
    screen._cases(root)
    listed = _count(monkeypatch)
    with screen.cases_held():
        first = screen._cases(root)
        assert screen._cases(root) is first and len(first) == 3
        assert len(listed) == 1
    screen._cases(root)
    screen._cases(root)
    assert len(listed) == 3


def test_each_lane_is_filtered_once_and_lanes_do_not_share_an_answer(tmp_path):
    root = _root(tmp_path)
    with screen.cases_held():
        svg = screen._lane_cases(root, "svg")
        img = screen._lane_cases(root, "image")
        assert [c.id for c in svg] == ["icon-gear", "logo-mark"]
        assert [c.id for c in img] == ["fizz"]
        assert screen._lane_cases(root, "svg") is svg
        assert screen._lane_cases(root, "image") is img


def test_a_nested_block_keeps_the_outer_reading_and_the_outermost_one_ends_it(tmp_path, monkeypatch):
    root = _root(tmp_path)
    screen._cases(root)
    listed = _count(monkeypatch)
    with screen.cases_held():
        screen._cases(root)
        with screen.cases_held():
            screen._cases(root)
        screen._cases(root)
        assert len(listed) == 1
    screen._cases(root)
    assert len(listed) == 2
