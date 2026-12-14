import hashlib
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.attachments.storage import AttachmentStorage, IntegrityError


KEY = "a" * 32


def digest(data):
    return hashlib.sha256(data).hexdigest()


def test_immutable_publish_and_ordered_merge(tmp_path):
    store = AttachmentStorage(tmp_path, 0)
    def publish(_):
        return store.write(KEY, 1, [b"cd"], 2, digest(b"cd"))

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(publish, range(2))) == [f"{KEY}/chunk-1"] * 2
    with pytest.raises(IntegrityError):
        store.write(KEY, 1, [b"ef"], 2, digest(b"ef"))
    with pytest.raises(FileNotFoundError):
        store.finalize(KEY, 2, 4, digest(b"abcd"))
    store.write(KEY, 0, [b"a", b"b"], 2, digest(b"ab"))
    result = store.finalize(KEY, 2, 4, digest(b"abcd"))
    assert (tmp_path / result).read_bytes() == b"abcd"
    assert store.verify(KEY, None, 4, digest(b"abcd"))
    (tmp_path / result).write_bytes(b"ABCD")
    assert not store.verify(KEY, None, 4, digest(b"abcd"))
    assert not list(tmp_path.rglob("*.staging"))


@pytest.mark.parametrize("payload", [b"", b"too long", b"xx"])
def test_invalid_stream_never_published(tmp_path, payload):
    store = AttachmentStorage(tmp_path, 0)
    with pytest.raises(IntegrityError):
        store.write(KEY, 0, [payload], 2, digest(b"ok"))
    assert not any(p.is_file() for p in tmp_path.rglob("*"))


def test_path_and_capacity(tmp_path):
    store = AttachmentStorage(tmp_path, 0)
    with pytest.raises(ValueError):
        store.write("../outside", 0, [b"a"], 1, digest(b"a"))
    with pytest.raises(OSError):
        store.check_capacity(1, 2**62)
    assert not list(tmp_path.iterdir())
