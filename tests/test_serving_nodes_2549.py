"""A serving home reads the machine's one nodes.yaml and the gateway's machine-wide state from the eval home. #2549, #2322, #2541, #2545."""
from __future__ import annotations

import json
import subprocess

from harness import cuts, delegations, gateway, gateway_degraded, gateway_key, gateway_switch, node_deploy, node_reach, node_state
from harness import nodes, paths, serving_accept as sa
from tests.test_serving_shared_2418 import SHARED, homes  # noqa: F401  (the fixture)
from tests.test_serving_store_2541 import _dry

MODEL = "Qwen2.5-7B-Instruct-Q4_K_M"
NODES = f"nodes:\n  - name: pc\n    api_base: http://node.invalid:18082/v1\n    engine: llama-server\n    models: [{MODEL}]\n"
BASE = f"""model_list:
  - model_name: {MODEL}
    engine: llama-server
    litellm_params:
      model: openai/{MODEL}
      api_base: http://127.0.0.1:8082/v1
      api_key: not-needed
"""


def _split(homes, monkeypatch):  # noqa: F811
    eval_home, serving = homes
    monkeypatch.delenv(nodes.ENV_VAR, raising=False)
    monkeypatch.setenv(paths.SHARED_ENV, SHARED)
    monkeypatch.setenv(paths.EVAL_HOME_ENV, str(eval_home))
    monkeypatch.setenv(paths.ENV_VAR, str(serving))
    return eval_home, serving


def _machine_wide():
    return [nodes.path(), nodes.record_path(), node_state._path("pc"), gateway_switch._drain_path(), gateway_switch._drain_path("pc"),
            node_reach.path(), node_deploy._failing("pc"), gateway_degraded.path(), gateway_key.platform_store("linux").path,
            cuts._spool_path(), delegations.spool_dir()]


def test_the_serving_gateway_routes_a_node_model_to_the_node_when_only_the_eval_home_has_nodes_yaml(homes, monkeypatch, tmp_path):  # noqa: F811
    eval_home, serving = _split(homes, monkeypatch)
    (eval_home / "nodes.yaml").write_text(NODES, encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(BASE, encoding="utf-8")
    assert not (serving / "nodes.yaml").exists()
    got = {e["model_name"]: e for e in gateway.served(cfg, defaults={})["model_list"]}
    assert got[MODEL]["node"] == "pc" and got[MODEL]["litellm_params"]["api_base"] == "http://node.invalid:18082/v1"
    assert got[f"{MODEL}@local"]["litellm_params"]["api_base"].startswith("http://127.0.0.1")


def test_the_files_the_gateway_and_its_readers_share_are_the_eval_home_s_from_both_homes(homes, monkeypatch):  # noqa: F811
    eval_home, serving = _split(homes, monkeypatch)
    from_serving = _machine_wide()
    monkeypatch.setenv(paths.ENV_VAR, str(eval_home))
    assert from_serving == _machine_wide()
    assert all(str(p).startswith(str(eval_home)) for p in from_serving)


def test_a_lone_home_keeps_all_of_them_in_itself(homes, monkeypatch):  # noqa: F811
    eval_home, _ = homes
    monkeypatch.delenv(nodes.ENV_VAR, raising=False)
    monkeypatch.setenv(paths.ENV_VAR, str(eval_home))
    assert all(str(p).startswith(str(eval_home)) for p in _machine_wide())
    assert nodes.path() == eval_home / "nodes.yaml"


def test_the_sohot_nodes_override_still_names_the_file(homes, monkeypatch, tmp_path):  # noqa: F811
    _split(homes, monkeypatch)
    monkeypatch.setenv(nodes.ENV_VAR, str(tmp_path / "mine.yaml"))
    assert nodes.path() == tmp_path / "mine.yaml"


def test_the_nodes_command_prints_the_file_a_home_reads(homes, monkeypatch, capsys):  # noqa: F811
    eval_home, _ = _split(homes, monkeypatch)
    assert nodes.main(["path", "--serving"]) == 0
    assert capsys.readouterr().out.strip() == str(eval_home / "nodes.yaml")


def test_the_dry_run_names_the_nodes_file_each_home_reads(tmp_path):
    proc = _dry(tmp_path)
    assert proc.returncode == 0, proc.stderr
    want = str(tmp_path / "eval" / "nodes.yaml")
    assert f"nodes file, eval home     {want}" in proc.stdout
    assert f"nodes file, serving home  {want}" in proc.stdout


def test_the_dry_run_refuses_when_the_homes_would_read_different_nodes_files(tmp_path):
    fake = '#!/bin/sh\ncase "$*" in *harness.nodes*--serving*) echo "serving/nodes.yaml";; *harness.nodes*) echo "eval/nodes.yaml";; *) echo "sqlite x";; esac\n'
    proc = _dry(tmp_path, python3=fake)
    assert proc.returncode == 1
    assert "read different nodes files" in proc.stderr


def _facts(eval_nodes, serving_nodes):
    from tests.test_serving_accept_2532 import facts
    got = facts()
    got.nodes = lambda: {"eval": eval_nodes, "serving": serving_nodes}
    return got


def test_the_acceptance_check_fails_when_the_serving_home_would_route_a_node_model_locally():
    from tests.test_serving_accept_2532 import CLOSED, by, rec
    got = by(sa.judge(rec(), _facts({"pc": ["m1", "m2"]}, {"pc": ["m1"]}), CLOSED))["nodes"]
    assert got["status"] == "FAIL" and "m2" in got["evidence"] and "pc" in got["evidence"]
    assert by(sa.judge(rec(), _facts({"pc": ["m1"]}, {}), CLOSED))["nodes"]["status"] == "FAIL"
    assert by(sa.judge(rec(), _facts({"pc": ["m1"]}, {"pc": ["m1"]}), CLOSED))["nodes"]["status"] == "PASS"
    assert by(sa.judge(rec(), _facts({}, {}), CLOSED))["nodes"]["status"] == "PASS"


def test_the_live_nodes_are_each_home_s_own_answer(tmp_path):
    calls = []

    def run(cmd, **kw):
        calls.append(kw["env"])
        mine = {"pc": ["m1"]} if "LH_ROLE" not in kw["env"] else {}
        return subprocess.CompletedProcess(cmd, 0, stdout="note\n" + json.dumps(mine) + "\n")

    got = sa.live_nodes(run=run, eval_home=tmp_path / "eval")
    assert got == {"eval": {"pc": ["m1"]}, "serving": {}}
    assert calls[0]["LH_ROLE"] == "serving" and calls[0]["LH_EVAL_HOME"] == str(tmp_path / "eval")


def test_a_home_whose_nodes_cannot_be_read_is_not_green(tmp_path):
    got = sa.live_nodes(run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout=""), eval_home=tmp_path)
    assert got["serving"] is None
    from tests.test_serving_accept_2532 import CLOSED, by, rec
    assert by(sa.judge(rec(), _facts({"pc": ["m1"]}, None), CLOSED))["nodes"]["status"] == "FAIL"


def test_routed_names_each_node_s_models_the_serving_home_reads(homes, monkeypatch):  # noqa: F811
    eval_home, _ = _split(homes, monkeypatch)
    (eval_home / "nodes.yaml").write_text(NODES, encoding="utf-8")
    assert nodes.routed(True) == {"pc": [MODEL]}
