"""monit's probes of the MCP port: exit 1 when /status.json (or, with `mcp`, an MCP initialize) does not answer within STATUS_PROBE_S. #2310, #2313."""
from __future__ import annotations

import json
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


INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "monit-probe", "version": "1"}}}


def mcp_url(environ=None) -> str:
    return url(environ).removesuffix("/status.json") + "/mcp"


def mcp_probe(opener=None, environ=None) -> str:
    """'' when an MCP initialize on the server's port answers a result in time, else what went wrong. #2313."""
    req = urllib.request.Request(mcp_url(environ), data=json.dumps(INITIALIZE).encode(), method="POST",
                                 headers={"content-type": "application/json", "accept": "application/json, text/event-stream"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=STATUS_PROBE_S) as got:
            code, body = getattr(got, "status", 200), got.read(65536).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return f"the MCP server answered HTTP {exc.code}"
    except (OSError, ValueError) as exc:
        return f"the MCP server did not answer an initialize within {STATUS_PROBE_S:g} s: {exc}"
    if code != 200:
        return f"the MCP server answered HTTP {code}"
    return "" if "serverInfo" in body else "the MCP server answered an initialize without a result"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["mcp"]:
        said = mcp_probe()
        print(said or "the MCP server answers an initialize")
    else:
        said = probe()
        print(said or "the status page answers")
    return 1 if said else 0


if __name__ == "__main__":
    sys.exit(main())
