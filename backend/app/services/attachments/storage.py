"""Local immutable files. Call from a worker/thread outside a DB write transaction."""
import hashlib
import os
import re
import shutil
import tempfile
from collections.abc import Iterable, Iterator
from pathlib import Path


class IntegrityError(ValueError):
    """Bytes differ from the committed size or digest."""


class AttachmentStorage:
    def __init__(self, root: Path, minimum_free_bytes: int):
        if minimum_free_bytes < 0:
            raise ValueError("negative disk watermark")
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.minimum_free_bytes = minimum_free_bytes

    def check_capacity(self, required_bytes: int, reserved_bytes: int = 0) -> None:
        """Admission check; caller serializes and records outstanding reservations."""
        if min(required_bytes, reserved_bytes) < 0:
            raise ValueError("negative space requirement")
        if shutil.disk_usage(self.root).free < required_bytes + reserved_bytes + self.minimum_free_bytes:
            raise OSError("attachment storage capacity exhausted")

    def _path(self, attachment_id: str, index: int | None) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", attachment_id):
            raise ValueError("invalid server attachment id")
        if index is not None and (type(index) is not int or index < 0):
            raise ValueError("invalid chunk index")
        directory = self.root / attachment_id
        name = "original" if index is None else f"chunk-{index}"
        path = directory / name
        if path.resolve() != path:
            raise ValueError("unexpected storage link")
        return path

    def _blocks(self, path: Path) -> Iterator[bytes]:
        with path.open("rb") as stream:
            while block := stream.read(256 * 1024):
                yield block

    def publish_staged_chunk(self, temporary: Path, attachment_id: str, index: int) -> str:
        """Caller holds the manifest write lock and has checked that no row exists."""
        path = self._path(attachment_id, index)
        path.parent.mkdir(exist_ok=True)
        os.replace(temporary, path)
        return path.relative_to(self.root).as_posix()

    def discard_chunks(self, attachment_id: str) -> None:
        directory = self._path(attachment_id, 0).parent
        for path in directory.glob("chunk-*"):
            path.unlink(missing_ok=True)

    def verify(self, attachment_id: str, index: int | None, size: int, sha256: str) -> bool:
        """Reconcile a committed manifest with disk after an interrupted operation."""
        path = self._path(attachment_id, index)
        try:
            if path.stat().st_size != size:
                return False
            digest = hashlib.sha256()
            for block in self._blocks(path):
                digest.update(block)
            return digest.hexdigest() == sha256
        except FileNotFoundError:
            return False

    def write(self, attachment_id: str, index: int | None, blocks: Iterable[bytes],
              size: int, sha256: str) -> str:
        path = self._path(attachment_id, index)
        if size <= 0 or not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise ValueError("invalid file manifest")
        self.check_capacity(size)
        path.parent.mkdir(exist_ok=True)
        digest = hashlib.sha256()
        received = 0
        fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".staging")
        try:
            with os.fdopen(fd, "wb") as stream:
                for block in blocks:
                    received += len(block)
                    if received > size:
                        raise IntegrityError("size exceeded")
                    stream.write(block)
                    digest.update(block)
                if received != size or digest.hexdigest() != sha256:
                    raise IntegrityError("size or digest mismatch")
                stream.flush()
                os.fsync(stream.fileno())
            try:
                # Same-volume atomic publish; concurrent retries cannot overwrite a winner.
                os.link(temporary, path)
            except FileExistsError:
                if not self.verify(attachment_id, index, size, sha256):
                    raise IntegrityError("published file conflicts with manifest")
        finally:
            os.unlink(temporary)
        return path.relative_to(self.root).as_posix()

    def finalize(self, attachment_id: str, chunk_count: int, size: int, sha256: str) -> str:
        def ordered_blocks():
            for index in range(chunk_count):
                yield from self._blocks(self._path(attachment_id, index))

        return self.write(attachment_id, None, ordered_blocks(), size, sha256)

    def staged_original(self, attachment_id: str, token: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            raise ValueError("invalid lease token")
        return self._path(attachment_id, None).with_name(f"{token}.staging")

    def original(self, attachment_id: str) -> Path:
        return self._path(attachment_id, None)

    def prepare_original(self, attachment_id: str, token: str, count: int, size: int, sha256: str):
        self.check_capacity(size)
        digest = hashlib.sha256()
        total = 0
        with self.staged_original(attachment_id, token).open("xb") as output:
            for index in range(count):
                for block in self._blocks(self._path(attachment_id, index)):
                    total += len(block)
                    if total > size:
                        raise IntegrityError("size exceeded")
                    digest.update(block)
                    output.write(block)
            if total != size or digest.hexdigest() != sha256:
                raise IntegrityError("size or digest mismatch")
            output.flush()
            os.fsync(output.fileno())

    def publish_original(self, attachment_id: str, token: str) -> str:
        path = self._path(attachment_id, None)
        os.replace(self.staged_original(attachment_id, token), path)
        return path.relative_to(self.root).as_posix()
