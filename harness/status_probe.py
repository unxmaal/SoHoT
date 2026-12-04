"""monit's status page check: exit 1 when /status.json does not answer within STATUS_PROBE_S. #2310."""
from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request

#: Seconds the status page may take to answer before monit counts a failed check; under monit's own timeout.
STATUS_PROBE_S = 20.0
PORT_VAR, PORT = "MCP_PORT", 8899


def url(environ=None) -> str:
    environ = os.environ if environ is None else environ
    return f"http://127.0.0.1:{int(environ.get(PORT_VAR) or PORT)}/status.json"


def probe(opener=None, environ=None) -> str:
    """'' when the page answers 200 in time, else what went wrong."""
    try:
        with (opener or urllib.request.urlopen)(url(environ), timeout=STATUS_PROBE_S) as got:
            code = getattr(got, "status", 200)
    except urllib.error.HTTPError as exc:
        return f"the status page answered HTTP {exc.code}"
    except (OSError, ValueError) as exc:
        return f"the status page did not answer within {STATUS_PROBE_S:g} s: {exc}"
    return "" if code == 200 else f"the status page answered HTTP {code}"


def main() -> int:
    said = probe()
    print(said or "the status page answers")
    return 1 if said else 0


if __name__ == "__main__":
    sys.exit(main())
