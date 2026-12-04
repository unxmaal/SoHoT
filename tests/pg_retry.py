"""A connect that waits out the host port forwarder in front of a docker Postgres when it drops new connections in a burst. #2203."""
import os
import time

BUDGET_S = 180.0
DROPPED = "server closed the connection unexpectedly"
STATS_ENV = "SOHOT_PG_STATS"
COUNT = {"connects": 0, "retries": 0}
WHY: list = []


def record(path=None):
    """Append this process's connect and retry counts to the file the Makefile sums after the run."""
    path = path or os.environ.get(STATS_ENV)
    if path and COUNT["connects"]:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{COUNT['connects']} {COUNT['retries']}\n")
            f.writelines(f"! {w}\n" for w in WHY[:5])


def retrying(real, sleep=time.sleep, budget: float = BUDGET_S, counted: bool = False):
    import psycopg

    def connect(*args, **kwargs):
        waited, delay = 0.0, 0.5
        COUNT["connects"] += counted
        while True:
            try:
                return real(*args, **kwargs)
            except psycopg.OperationalError as exc:
                if DROPPED not in str(exc) or waited >= budget:
                    raise
                COUNT["retries"] += counted
                WHY.extend([" ".join(str(exc).split())[:300]] * counted)
                sleep(delay)
                waited, delay = waited + delay, min(delay * 2, 10.0)
    connect.real = real
    return connect
