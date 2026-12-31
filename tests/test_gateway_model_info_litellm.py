"""A7 and A17 on the pinned LiteLLM: /v1/model/info carries an agent model's context, and its sampling reaches the upstream.

Needs litellm, which the suite does not install: `make test-litellm`.
"""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

pytest.importorskip("litellm", reason="needs litellm: make test-litellm")
httpx = pytest.importorskip("httpx")

from harness import agent_models, gateway  # noqa: E402
from tests import conftest  # noqa: E402
from tests.fake_openai import FakeOpenAI  # noqa: E402

pytestmark = pytest.mark.litellm
KEY = "sk-test-agent"


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _completion(b):
    return {"id": "x", "object": "chat.completion", "created": 1, "model": b["model"],
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "hi"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


@pytest.fixture
def proxy(tmp_path):
    with FakeOpenAI() as fake:
        fake.reply(_completion)
        params = {"model": "openai/up", "api_base": fake.url + "/v1", "api_key": "not-needed"}
        cfg = tmp_path / "config.yaml"
        cfg.write_text(yaml.safe_dump({
            "model_list": [gateway.agent_entry(agent_models.by_name(n), dict(params))
                           for n in ("ornith-35b", "qwen3-14b")],
            "litellm_settings": {"num_retries": 0},
            "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY"}}), encoding="utf-8")
        port = _free_port()
        log = open(tmp_path / "proxy.log", "w", encoding="utf-8")
        proc = subprocess.Popen(
            [str(Path(sys.executable).parent / "litellm"), "--config", str(cfg), "--host", "127.0.0.1",
             "--port", str(port)],
            env={**os.environ, "LITELLM_MASTER_KEY": KEY, "LITELLM_LOCAL_MODEL_COST_MAP": "True"},
            stdout=log, stderr=subprocess.STDOUT)
        base = f"http://127.0.0.1:{port}"
        deadline = time.time() + conftest.CHILD_RUN_S
        last = None
        try:
            while True:
                try:
                    if httpx.get(f"{base}/v1/models", headers={"Authorization": f"Bearer {KEY}"},
                                 timeout=2).status_code == 200:
                        break
                except httpx.HTTPError as exc:
                    last = exc
                if time.time() > deadline:
                    pytest.fail(f"last error: {last!r}\n"
                                + (tmp_path / "proxy.log").read_text(encoding="utf-8")[-4000:])
                time.sleep(0.5)
            yield base, fake
        finally:
            proc.terminate()
            proc.wait(10)
            log.close()


def test_model_info_endpoint_lists_agent_context(proxy):
    base, _ = proxy
    r = httpx.get(f"{base}/v1/model/info", headers={"Authorization": f"Bearer {KEY}"}, timeout=30)
    assert r.status_code == 200
    item = next(i for i in r.json()["data"] if i["model_name"] == "ornith-35b")
    assert item["model_info"]["max_input_tokens"] == 131072
    assert item["model_info"]["sohot_agent"] is True


def test_sampling_reaches_the_upstream(proxy):
    base, fake = proxy
    r = httpx.post(f"{base}/v1/chat/completions", headers={"Authorization": f"Bearer {KEY}"}, timeout=60,
                   json={"model": "qwen3-14b", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200
    body = fake.requests[-1]["body"]
    assert body["temperature"] == 0.6
    assert body["top_k"] == 20
