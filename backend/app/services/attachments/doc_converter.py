"""Run the B01 text converter in a disposable, network-isolated Linux container."""
import re
import subprocess
from pathlib import Path
from uuid import uuid4


def convert_doc(source: Path, image: str, *, timeout: int, max_bytes: int) -> str:
    """Use a locally provisioned image ID containing antiword and UTF-8.txt."""
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("DOC 转换镜像需要固定为本地 SHA-256 ID")
    if timeout <= 0 or max_bytes <= 0:
        raise ValueError("DOC 转换限制必须为正数")
    name = f"ai-career-doc-{uuid4().hex}"
    with source.open("rb") as original:
        if original.read(8) != bytes.fromhex("D0CF11E0A1B11AE1"):
            raise ValueError("文件不是支持的二进制 Word 文档")
        original.seek(0)
        # File size limit applies to the regular output file, before stdout is read.
        command = [
            "docker", "run", "--rm", "--pull=never", "--name", name, "--interactive",
            "--network=none", "--read-only", "--user=65534:65534", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--memory=128m", "--memory-swap=128m",
            "--pids-limit=16", "--cpus=1", "--log-driver=none",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
            "--ulimit", f"fsize={max_bytes}:{max_bytes}", "--entrypoint=/usr/bin/timeout", image,
            "--kill-after=2s", f"{timeout}s", "/bin/sh", "-ec",
            "/usr/bin/antiword -m UTF-8.txt - > /tmp/text && cat /tmp/text",
        ]
        try:
            result = subprocess.run(command, stdin=original, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=timeout, check=True)
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
            # Killing the CLI alone may leave the daemon-owned process running.
            subprocess.run(["docker", "rm", "--force", name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10, check=False)
            raise
    text = result.stdout.decode("utf-8")
    if not text.strip():
        raise ValueError("DOC 未提取到可用文字")
    return text
