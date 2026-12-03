# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289.
def _rw_run(g, impl):
    ns = {}
    exec(impl, ns)
    names = [k for k in ns if not k.startswith("__")]
    tests = [g[k] for k in sorted(g) if k.startswith("test_") and callable(g[k])]
    if not tests:
        return False
    saved = {k: g[k] for k in names if k in g}
    g.update({k: ns[k] for k in names})
    try:
        for t in tests:
            t()
        return True
    except Exception:
        return False
    finally:
        for k in names:
            g.pop(k, None)
        g.update(saved)


def _rw_kills(g, good, bad):
    return _rw_run(g, good) and not _rw_run(g, bad)
