"""Opt-in real Linux container smoke test, with a generated Word 97 fixture."""
import os
import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from app.services.attachments.doc_converter import convert_doc


@pytest.fixture
def runtime():
    image = os.environ.get("B01_TEST_IMAGE")
    fixture = os.environ.get("B01_TEST_DOC")
    if not image and not fixture:
        pytest.skip("B01 real converter image and synthetic Word 97 sample not configured")
    assert image and fixture, "configure both B01_TEST_IMAGE and B01_TEST_DOC"
    return Path(fixture), image


def test_real_word97_conversion(runtime):
    text = convert_doc(*runtime, timeout=30, max_bytes=65536)
    assert text.index("B01-START") < text.index("求职经历") < text.index("B01-END")


@pytest.mark.asyncio
async def test_real_word97_upload_worker_preview(runtime, async_client, tmp_path, monkeypatch):
    from app.config import get_settings
    from app.workers.attachments import run_one
    from tests.test_attachment_uploads import API, login, sha

    sample, image = runtime
    monkeypatch.setenv("CHAT_ATTACHMENTS_ENABLED", "true")
    monkeypatch.setenv("ATTACHMENT_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("ATTACHMENT_DOC_IMAGE", image)
    owner = await login(async_client)
    data = sample.read_bytes()
    response = await async_client.post(API, headers=owner, json=dict(client_upload_id=uuid4().hex,
        filename="合成样本.doc", declared_media_type="application/msword", size_bytes=len(data), sha256=sha(data)))
    assert response.status_code == 201
    upload = response.json()
    url = f"{API}/{upload['upload_id']}"
    for i in range(upload["chunk_count"]):
        chunk = data[i * upload["chunk_size"]:(i + 1) * upload["chunk_size"]]
        response = await async_client.put(f"{url}/chunks/{i}", content=chunk, headers={
            **owner, "Content-Type": "application/octet-stream", "X-Chunk-SHA256": sha(chunk)})
        assert response.status_code == 200
    assert (await async_client.post(url + "/complete", headers=owner)).status_code == 202
    assert await run_one(get_settings(), "b01-finalize")
    assert await run_one(get_settings(), "b01-parse")
    endpoint = "/api/attachments/" + upload["attachment_id"]
    meta = (await async_client.get(endpoint, headers=owner)).json()
    assert (meta["parse_status"], meta["result_version"]) == ("partial", 1)
    preview = (await async_client.get(endpoint + "/preview", headers=owner)).json()
    text = "".join(segment["text"] for segment in preview["segments"])
    assert text.index("B01-START") < text.index("求职经历") < text.index("B01-END")


def test_real_output_limit(runtime):
    # The fixture's verified plain text alone exceeds eight UTF-8 bytes.
    with pytest.raises(subprocess.CalledProcessError) as failure:
        convert_doc(*runtime, timeout=30, max_bytes=8)
    assert failure.value.returncode not in (125, 126, 127)


def test_real_timeout_reclaims_isolated_container(runtime, monkeypatch):
    from app.services.attachments import doc_converter

    token = uuid4()
    name = f"ai-career-doc-{token.hex}"
    run = subprocess.run

    def stall_conversion(command, **kwargs):
        if command[:2] == ["docker", "run"]:
            # Inject a slow payload while preserving the adapter's actual Docker
            # options, subprocess timeout and container cleanup.
            command = [*command[:-1], "sleep 60 && " + command[-1]]
        return run(command, **kwargs)

    monkeypatch.setattr(doc_converter, "uuid4", lambda: token)
    monkeypatch.setattr(subprocess, "run", stall_conversion)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(convert_doc, *runtime, timeout=15, max_bytes=65536)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            observed = run(["docker", "container", "inspect", name], capture_output=True, timeout=5)
            if observed.returncode == 0:
                container = json.loads(observed.stdout)[0]
                if container["State"]["Running"]:
                    break
            if future.done():
                future.result()
            time.sleep(0.2)
        else:
            pytest.fail("未观察到运行中的本次测试容器")
        config = container["HostConfig"]
        assert config["NetworkMode"] == "none" and config["ReadonlyRootfs"]
        assert config["Memory"] == 128 * 1024**2 and config["PidsLimit"] == 16
        assert config["NanoCpus"] == 1_000_000_000 and container["Config"]["User"] == "65534:65534"
        with pytest.raises(subprocess.TimeoutExpired):
            future.result(timeout=30)
    # A successful daemon query distinguishes removal from an unavailable daemon.
    remaining = run(["docker", "ps", "-aq", "--filter", f"name=^/{name}$"],
                    capture_output=True, timeout=5, check=True)
    assert not remaining.stdout.strip()
