import subprocess
import threading
from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.services.attachments.doc_converter import convert_doc


IMAGE = "sha256:" + "a" * 64


def test_rejects_invalid_doc_before_launch(tmp_path):
    source = tmp_path / "sample.doc"
    source.write_bytes(b"not a Word file")
    with patch("subprocess.run") as run, pytest.raises(ValueError, match="Word"):
        convert_doc(source, IMAGE, timeout=10, max_bytes=4096)
    run.assert_not_called()


@pytest.mark.parametrize("times_out", [False, True])
def test_isolated_launch_and_timeout_cleanup(tmp_path, times_out):
    source = tmp_path / "sample.doc"
    source.write_bytes(bytes.fromhex("D0CF11E0A1B11AE1"))
    result = subprocess.CompletedProcess([], 0, stdout="求职经历".encode())
    with patch("subprocess.run") as run:
        if times_out:
            run.side_effect = [subprocess.TimeoutExpired("docker", 10), result]
            with pytest.raises(subprocess.TimeoutExpired):
                convert_doc(source, IMAGE, timeout=10, max_bytes=4096)
        else:
            run.return_value = result
            assert convert_doc(source, IMAGE, timeout=10, max_bytes=4096) == "求职经历"
        command = run.call_args_list[0].args[0]
        assert {"--network=none", "--read-only", "--pull=never", IMAGE, "fsize=4096:4096"} <= set(command)
        if times_out:
            name = command[command.index("--name") + 1]
            assert run.call_args_list[1].args[0] == ["docker", "rm", "--force", name]


@pytest.mark.asyncio
async def test_doc_worker_discards_conversion_after_lease_loss(monkeypatch):
    from app.config import Settings
    from app.workers import attachments

    release = threading.Event()

    def convert(*args, **kwargs):
        assert release.wait(timeout=3)
        return "旧租约产生的正文"

    async def lose_lease(work):
        release.set()
        return False

    finish = AsyncMock()
    monkeypatch.setattr(attachments, "convert_doc", convert)
    monkeypatch.setattr(attachments.jobs, "LEASE_SECONDS", 0.03)
    monkeypatch.setattr(attachments.jobs, "heartbeat", lose_lease)
    monkeypatch.setattr(attachments.jobs, "finish", finish)
    await attachments.run_doc(Mock(), Settings(_env_file=None, attachment_doc_image=IMAGE), Mock())
    assert release.is_set()
    finish.assert_not_awaited()
