"""A discovery source that fails its reads in a row is named on Needs-you, not left as 'could not read'. #2227."""
from __future__ import annotations

from harness import feeds, needs_you
from harness import memory_store as ms
from harness import status_view as sv
from tests.test_status_view_2078 import NOW, _gather, _tiles


def _fail(source, times):
    for _ in range(times):
        feeds.record_failure(source, "https://example.invalid/feed: HTTP 404")


def _dead_keys(r):
    return [c["key"] for c in needs_you.conditions(r)]


def test_a_source_that_failed_dead_after_reads_in_a_row_is_named_on_needs_you(tmp_path):
    _fail("mlx-releases", feeds.DEAD_AFTER)
    r = _gather(tmp_path)
    assert "feed-dead-mlx-releases" in _dead_keys(r)
    assert any("mlx-releases" in b and "HTTP 404" in b for b in r["banner"])
    state, head = _tiles(r)["discovery"]
    assert state == sv.WARN and "mlx-releases" in head


def test_one_failure_short_of_the_knob_raises_nothing_and_a_good_read_clears_it(tmp_path):
    _fail("mlx-releases", feeds.DEAD_AFTER - 1)
    assert "feed-dead-mlx-releases" not in _dead_keys(_gather(tmp_path))
    _fail("mlx-releases", 1)
    assert "feed-dead-mlx-releases" in _dead_keys(_gather(tmp_path))
    feeds.record_fetch("mlx-releases")
    assert "feed-dead-mlx-releases" not in _dead_keys(_gather(tmp_path))


def test_a_rate_limited_source_is_deferred_not_dead(tmp_path):
    for _ in range(feeds.DEAD_AFTER + 2):
        feeds.record_failure("mlx-releases", "HTTP 429", deferred=True)
    assert feeds.dead() == []


def test_the_three_reddit_feeds_are_retired_with_the_reason_and_never_read_or_flagged(tmp_path):
    names = ("reddit-sd-week", "reddit-sd-recap", "reddit-localllama-week")
    by = {s.name: s for s in feeds.DEFAULT_SOURCES}
    for n in names:
        assert not by[n].enabled and "#2227" in by[n].note and "404" in by[n].note
        _fail(n, feeds.DEAD_AFTER + 5)
    assert feeds.dead() == []
    rows = {r["name"]: r for r in feeds.staleness()}
    assert not any(rows[n]["stale"] for n in names)
    assert not any(n in hits for hits in feeds.reach().values() for n in names)


def test_a_disabled_or_unknown_source_is_never_named(tmp_path):
    _fail("no-such-source", feeds.DEAD_AFTER + 1)
    off = feeds.Source("off", "https://example.invalid/x", enabled=False)
    _fail(off, feeds.DEAD_AFTER + 1)
    assert feeds.dead() == []
