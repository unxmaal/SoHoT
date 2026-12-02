"""#2245: a rolling 24 h download cap with no 30 d cap, and the day's stop when Hugging Face warns of its quota or throttles."""
from __future__ import annotations

import logging
import time

import pytest
from test_needs_you_2134 import NOW, gather, keys
from test_refetch_2161 import GIB, _downloaded, _last, _queued

from harness import discovery_flow, ds4, egress, fetching, gguf, knobs, reasons, refetch
from harness import memory_store as ms
from harness import status_view as sv

SHIPPED_DAY_CAP = egress.DAY_CAP_BYTES
REPO = "Org/Model-7B"
QUOTA_TEXT = "Warning: you have used a lot of egress this month; the account will be throttled or blocked at its 30 day quota"


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    monkeypatch.setattr(egress, "path", lambda: tmp_path / egress.FILE)
    monkeypatch.setattr(refetch, "path", lambda: tmp_path / refetch.FILE)
    monkeypatch.setattr(egress, "DAY_CAP_BYTES", 100 * (1 << 30))


@pytest.fixture
def conn():
    c = ms.connect()
    try:
        yield c
    finally:
        c.close()


def _spend(conn, gib, ago_s=600.0, repo="Org/Old"):
    _downloaded(conn, f"{repo}-{ago_s}-{gib}", gib=gib, ago_s=ago_s)


class _Throttled(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.response = type("R", (), {"status_code": code})()


# ---- the cap, counted from the store's download rows ---------------------------------------------

@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/egress.py:spent:downloads")
def test_the_window_counts_only_the_last_24_h_of_every_row_including_removed_ones(conn):
    _spend(conn, 30, ago_s=3600)
    _spend(conn, 50, ago_s=3 * 86400)
    _spend(conn, 70, ago_s=40 * 86400)
    (day,) = egress.windows(conn)
    assert day["used"] == 30 * GIB


def test_a_download_that_would_pass_the_24_h_cap_is_refused_and_one_that_fits_is_not(conn):
    _spend(conn, 90)
    assert egress.refusal(conn, int(5 * GIB)) is None
    hold = egress.refusal(conn, int(15 * GIB))
    assert hold.limit == "egress_day_gib" and hold.cap_gib == 100 and "24 h" in hold.why


def test_the_daily_cap_is_150_gib_and_a_download_past_it_is_refused(monkeypatch, conn):
    monkeypatch.setattr(egress, "DAY_CAP_BYTES", SHIPPED_DAY_CAP)
    assert SHIPPED_DAY_CAP == 150 * (1 << 30)
    _spend(conn, 140)
    assert egress.refusal(conn, int(5 * GIB), now=time.time()) is None
    assert egress.refusal(conn, int(15 * GIB), now=time.time()).cap_gib == 150


@pytest.mark.parametrize("ago_days", [1.5, 5, 20, 29])
def test_a_month_of_heavy_downloads_blocks_nothing_while_the_day_is_empty(conn, ago_days):
    _spend(conn, 5000, ago_s=ago_days * 86400)
    assert egress.refusal(conn, int(20 * GIB)) is None
    assert [w["name"] for w in egress.windows(conn)] == ["24 h"]


def test_the_caps_are_registered_knobs_with_limits_and_only_the_day_cap_exists():
    got = set(knobs.limit_units())
    assert "egress_day_gib" in got and "egress_month_gib" not in got
    assert not hasattr(egress, "MONTH_CAP_BYTES")


# ---- a candidate over the remaining budget waits, recorded as a limit, not declined ------------------

def test_a_screen_over_the_remaining_budget_downloads_nothing_and_is_queued_as_a_limit(conn):
    _spend(conn, 95)
    _queued(conn, REPO, gib=18.4)
    got = fetching.for_test(conn, fetching.row(conn, REPO), free=900 * GIB, floor=0, sizer=lambda r: 0,
                            snapshot=lambda *a, **k: pytest.fail("downloaded over the cap"))
    assert not got["ok"] and "24 h" in got["why"]
    tier, outcome, reason, until = _last(conn, REPO)
    assert (outcome, reason) == ("queued", reasons.LIMIT) and until == "limit:egress_day_gib>100"


def test_a_measure_over_the_remaining_budget_fetches_nothing_and_stays_queued(conn):
    _spend(conn, 95)
    _queued(conn, REPO, gib=18.4, state="screened")
    why = fetching.ensure(conn, REPO, snapshot=lambda *a, **k: pytest.fail("downloaded over the cap"), free=900 * GIB, floor=0)
    assert "24 h" in why
    assert _last(conn, REPO)[1] == "screened"


def test_a_screen_inside_the_budget_still_downloads(conn, tmp_path):
    _queued(conn, REPO, gib=1)
    seen = []
    fetching.for_test(conn, fetching.row(conn, REPO), free=900 * GIB, floor=0, sizer=lambda r: 0,
                      snapshot=lambda **k: seen.append(k["repo_id"]) or str(tmp_path))
    assert seen == [REPO]


# ---- HF's warning and a throttle stop the day -----------------------------------------------------

@pytest.mark.parametrize("text", [QUOTA_TEXT, "429 Client Error: Too Many Requests for url", "403 Client Error: Forbidden: rate limit exceeded",
                                  "You have exceeded your monthly bandwidth quota"])
def test_the_quota_warning_and_a_throttle_are_detected(text):
    assert egress.detect(text)


@pytest.mark.parametrize("text", ["", "downloaded 3 files", "403 Client Error: Cannot access gated repo, request access", "HTTP 403: private repo, no token"])
def test_ordinary_output_and_an_access_refusal_are_not_a_throttle(text):
    assert egress.detect(text) == ""


@pytest.mark.parametrize("code", [429, 403])
def test_a_throttled_download_stops_fetching_for_the_day(conn, code):
    def snap(**k):
        raise _Throttled(code, f"{code} Client Error for url")
    with pytest.raises(fetching.FetchError):
        fetching.download(REPO, snapshot=snap, conn=conn)
    assert "fetching resumes tomorrow" in egress.stopped()
    with pytest.raises(fetching.Capped):
        fetching.download(REPO, snapshot=lambda **k: pytest.fail("fetched in a stopped day"), conn=conn)


def test_a_gated_403_does_not_stop_the_day(conn):
    def snap(**k):
        raise _Throttled(403, "403 Client Error: gated repo, request access")
    with pytest.raises(fetching.FetchError):
        fetching.download(REPO, snapshot=snap, conn=conn)
    assert egress.stopped() == ""


def test_the_quota_warning_hf_prints_during_a_download_stops_the_day_though_it_lands(conn, tmp_path):
    def snap(**k):
        logging.getLogger("huggingface_hub").warning(QUOTA_TEXT)
        return str(tmp_path)
    assert fetching.download(REPO, snapshot=snap, conn=conn) == str(tmp_path)
    assert egress.stopped()


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/egress.py:stopped:except")
def test_an_unreadable_stop_file_is_not_read_as_no_stop(tmp_path):
    assert egress.stopped(NOW) == ""
    (tmp_path / egress.FILE).write_text("{not json", encoding="utf-8")
    assert "unreadable" in egress.stopped(NOW)


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/egress.py:stop")
def test_the_stop_lifts_at_midnight():
    egress.stop("429", now=NOW)
    assert egress.stopped(NOW + 60)
    assert egress.stopped(NOW + 86400) == ""


def test_a_stopped_day_refuses_a_gguf_and_a_ds4_fetch_before_they_begin(conn):
    egress.stop("429")
    for call in (lambda: gguf.download(REPO, "m.gguf", hf_download=lambda *a: pytest.fail("fetched"), conn=conn),
                 lambda: ds4.fetch(ds4.MODELS[0].repo, ds4.MODELS[0].file, hf_download=lambda *a: pytest.fail("fetched"), conn=conn)):
        with pytest.raises(egress.Held):
            call()


# ---- the status page ------------------------------------------------------------------------------

def test_a_window_at_80_percent_raises_a_needs_you_line_and_one_below_does_not(conn, tmp_path):
    _spend(conn, 70)
    assert not [k for k in keys(gather(tmp_path)) if k.startswith("egress")]
    _spend(conn, 15)
    got = [k for k in keys(gather(tmp_path, now=time.time())) if k.startswith("egress")]
    assert got == ["egress-24h"]


def test_a_stopped_day_raises_a_needs_you_line(tmp_path):
    egress.stop("429 from the registry")
    assert "egress-stopped" in keys(gather(tmp_path, now=time.time()))


def test_the_flow_panel_shows_used_and_cap_for_both_windows(conn):
    _spend(conn, 40)
    now = time.time()
    html = sv._flow(discovery_flow.gather(conn, now), now, [])
    assert "24 h 40 of 100 GiB (40%)" in html and "30 d" not in html and "data-egress='ok'" in html
    egress.stop("429")
    html = sv._flow(discovery_flow.gather(conn, now), now, [])
    assert "data-egress='stopped'" in html and "fetching resumes tomorrow" in html


def test_a_capped_dependency_stops_the_rest_of_the_dependencies(conn):
    tried = []

    def fetch(dep):
        tried.append(dep)
        raise fetching.Capped(egress.Hold("24 h cap used", "egress_day_gib", 100.0))
    done, spent, waiting = fetching._fetch_needs("Org/T", ["Org/A", "Org/B"], bases=[], sizer=lambda r: int(GIB), free=900 * GIB,
                                                 floor=0, fetch=fetch)
    assert tried == ["Org/A"] and spent == 0 and "24 h cap used" in waiting[1]
