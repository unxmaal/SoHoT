"""#2246: the memory test releases the pins, fetches, screens, restores them, and records the memory at each step."""
import contextlib
import json

import pytest

from harness import memtest, screen_window

VM = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               1000.
Pages inactive:                           3000.
Pages speculative:                         100.
Pages purgeable:                            50.
File-backed pages:                        4000.
Anonymous pages:                          2000.
Pages occupied by compressor:              500.
"""


def _sysctl(level=1, swap="10.25M"):
    vals = {"kern.memorystatus_vm_pressure_level": str(level), "kern.memorystatus_level": "70",
            "vm.compressor.segment.swapout_regular": "5", "vm.swapusage": f"total = 12288.00M  used = {swap}  free = 1.00M"}
    return lambda name: vals.get(name, "")


class Fakes:
    def __init__(self, tmp_path, *, fetch="", rc=0, quiet=99999.0, refuse_open="", refuse_close="", fetch_raises=False,
                 swaps=(0.0, 0.0, 0.0), levels=(1, 1, 1), state="ready"):
        self.events, self.receipts, self.tmp = [], [], tmp_path
        self.fetch_why, self.rc, self.quiet = fetch, rc, quiet
        self.refuse_open, self.refuse_close, self.fetch_raises = refuse_open, refuse_close, fetch_raises
        self.swaps, self.levels, self.n, self.state = list(swaps), list(levels), 0, state

    def sample(self, label):
        i = min(self.n, len(self.swaps) - 1)
        self.n += 1
        self.events.append(f"sample:{label}")
        return {"label": label, "swap_used_gb": self.swaps[i], "pressure_level": self.levels[min(i, len(self.levels) - 1)]}

    @contextlib.contextmanager
    def window(self, hold, why):
        if self.refuse_open:
            raise screen_window.Refused(self.refuse_open)
        self.events.append("window:open")
        try:
            yield ["Ornith"]
        finally:
            self.events.append("window:restored")
        if self.refuse_close:
            raise screen_window.Refused(self.refuse_close)

    @contextlib.contextmanager
    def held(self, hold):
        self.events.append("lock")
        yield

    def fetch(self, repo):
        self.events.append("fetch")
        if self.fetch_raises:
            raise OSError("connection reset")
        return self.fetch_why

    def screen(self, row, deadline, tick):
        self.events.append("screen")
        tick()
        return {"returncode": self.rc}

    def steps(self):
        return memtest.Steps(
            sample=self.sample, plan=lambda repo: {"state": self.state, "why_not": "none", "candidate": "x:y"},
            quiet_s=lambda: self.quiet, window=self.window, held=self.held, on_disk=lambda repo: False, fetch=self.fetch,
            screen=self.screen, pins_back=lambda: self.events.append("pins_back") or True,
            cleanup=lambda repo: self.events.append("cleanup"), write=self._write, idle_s=1800.0, deadline_s=lambda row: 100.0)

    def _write(self, receipt):
        path = self.tmp / "memtest.json"
        path.write_text(json.dumps(receipt, default=str), encoding="utf-8")
        self.events.append("write")
        return str(path)


def _order(events, *names):
    at = [events.index(n) for n in names]
    assert at == sorted(at), events


def test_snapshot_reads_pressure_swap_free_inactive_and_file_cache():
    got = memtest.snapshot("load", 0.0, clock=lambda: 12.34, sysctl=_sysctl(level=2), vm_stat=lambda: VM)
    assert got["label"] == "load" and got["t_s"] == 12.3
    assert got["pressure_level"] == 2 and got["swap_used_gb"] == pytest.approx(0.01, abs=0.001)
    assert got["free_gb"] == 0.02 and got["inactive_gb"] == 0.05 and got["free_plus_inactive_gb"] == 0.07
    assert got["file_cache_gb"] == 0.06 and got["anonymous_gb"] == 0.03


def test_the_swap_in_gigabytes_is_read_from_either_unit():
    assert memtest.swap_used_gb("total = 1M used = 2048.00M free = 0M") == 2.0
    assert memtest.swap_used_gb("total = 1G used = 1.50G free = 0M") == 1.5
    assert memtest.swap_used_gb("") is None


def test_the_steps_run_in_order_and_the_receipt_holds_every_sample(tmp_path):
    f = Fakes(tmp_path)
    r = memtest.run("Qwen/Qwen-Image-2.1", f.steps())
    _order(f.events, "lock", "window:open", "sample:released", "fetch", "sample:after_fetch", "sample:load", "screen",
           "sample:run", "sample:after_run", "window:restored", "pins_back", "sample:restored", "cleanup", "write")
    assert [s["label"] for s in r["samples"]] == ["start", "released", "after_fetch", "load", "run", "after_run", "restored"]
    assert r["completed"] and r["restored"] is True and r["outcome"] == "completed" and r["fetched"] is True
    assert json.loads((tmp_path / "memtest.json").read_text(encoding="utf-8"))["repo"] == "Qwen/Qwen-Image-2.1"
    assert memtest.main("Qwen/Qwen-Image-2.1", f.steps(), say=lambda m: None) == 0


@pytest.mark.gauntlet("a-fact-about-the-harness-recorded-as-a-verdict-on-the-subject", site="harness/memtest.py:run")
def test_a_fetch_that_raises_still_restores_the_pins_and_writes_the_receipt(tmp_path):
    f = Fakes(tmp_path, fetch_raises=True)
    r = memtest.run("Qwen/Qwen-Image-2.1", f.steps())
    _order(f.events, "window:open", "fetch", "window:restored", "pins_back", "write")
    assert "screen" not in f.events
    assert r["restored"] is True and r["outcome"] == "harness_error" and "connection reset" in r["error"]
    assert not r["completed"]
    assert memtest.main("x", Fakes(tmp_path, fetch_raises=True).steps(), say=lambda m: None) == 1


def test_a_fetch_refused_for_disk_runs_no_screen_and_restores(tmp_path):
    f = Fakes(tmp_path, fetch="not enough disk")
    r = memtest.run("x", f.steps())
    assert "screen" not in f.events and r["restored"] is True
    assert r["outcome"] == "not_run" and "not enough disk" in r["error"]


def test_a_screen_that_fails_is_a_receipt_not_a_completed_run(tmp_path):
    f = Fakes(tmp_path, rc=1)
    r = memtest.run("x", f.steps())
    assert r["outcome"] == "screen_failed" and not r["completed"] and r["restored"] is True
    assert r["cache_blocks_screen"] is True
    assert memtest.main("x", Fakes(tmp_path, rc=1).steps(), say=lambda m: None) == 1


def test_pins_that_do_not_come_back_are_recorded_and_fail_the_run(tmp_path):
    f = Fakes(tmp_path, refuse_close="Ornith did not load back")
    r = memtest.run("x", f.steps())
    assert r["completed"] and "Ornith did not load back" in r["error"]
    assert "write" in f.events
    s = Fakes(tmp_path, refuse_close="Ornith did not load back").steps()
    s.pins_back = lambda: False
    assert memtest.run("x", s)["restored"] is False
    assert memtest.main("x", s, say=lambda m: None) == 1


def test_a_machine_with_a_recent_interactive_request_releases_nothing(tmp_path):
    f = Fakes(tmp_path, quiet=60.0)
    r = memtest.run("x", f.steps())
    assert r["outcome"] == "not_run" and "not idle" in r["error"]
    assert not {"lock", "window:open", "fetch", "screen"} & set(f.events)


def test_a_window_that_will_not_open_fetches_nothing(tmp_path):
    f = Fakes(tmp_path, refuse_open="the pinned set is not all loaded now")
    r = memtest.run("x", f.steps())
    assert r["outcome"] == "not_run" and "no window" in r["error"] and r["restored"] is None
    assert "fetch" not in f.events and "screen" not in f.events


def test_a_candidate_with_no_runner_is_not_fetched(tmp_path):
    f = Fakes(tmp_path, state="no-runner")
    r = memtest.run("x", f.steps())
    assert r["outcome"] == "not_run" and "fetch" not in f.events and "window:open" not in f.events


def test_swap_growth_or_pressure_past_normal_says_the_cache_blocks(tmp_path):
    quiet = memtest.run("x", Fakes(tmp_path, swaps=(1.0, 1.2, 1.3), levels=(1, 1, 1)).steps())
    assert quiet["swap_growth_gb"] == pytest.approx(0.3) and quiet["cache_blocks_screen"] is False
    swapped = memtest.run("x", Fakes(tmp_path, swaps=(1.0, 6.0, 8.0)).steps())
    assert swapped["swap_growth_gb"] == pytest.approx(7.0) and swapped["cache_blocks_screen"] is True
    warned = memtest.run("x", Fakes(tmp_path, levels=(1, 2, 1)).steps())
    assert warned["worst_pressure_level"] == 2 and warned["cache_blocks_screen"] is True
