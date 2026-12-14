import os
import sys
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import AttachmentLimits
from app.models import Base
from app.models.attachment import Attachment, AttachmentUpload, ChatMessageAttachment
from scripts.maintain_attachments import main, maintain


def test_retention_preview_execute_and_repeat(tmp_path):
    database = tmp_path / "test.db"
    root = tmp_path / "files"
    root.mkdir()
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for key in ("a"*32, "b"*32, "d"*32):
            live = key == "d"*32
            db.add(Attachment(id=key, user_id="u", filename="f", size_bytes=3, sha256="0"*64,
                upload_status="uploading", parse_status="pending", result_version=0, warnings=[], coverage={}))
            db.add(AttachmentUpload(id=key, user_id="u", attachment_id=key, client_upload_id=key,
                chunk_size=3, chunk_count=1, expires_at=int(time.time())+600 if live else 1,
                reserved_bytes=1 if live else 3, state="uploading", version=1))
            (root/key).mkdir()
            (root/key/"chunk-0").write_bytes(b"abc")
        db.add(ChatMessageAttachment(message_id="m", attachment_id="b"*32, result_version=1, ordinal=0, snapshot={}))
        db.commit()
    engine.dispose()
    orphan = root / ("c"*32)
    orphan.mkdir()
    (orphan/"original").write_bytes(b"x")
    (orphan/"unrecognized").write_bytes(b"keep")
    os.utime(orphan, (1, 1))
    limits = AttachmentLimits()
    preview = maintain(database, root, limits)
    assert (preview["expired"], preview["files"], preview["reserved_bytes_released"]) == (1, 3, 3)
    assert preview["quota_repairs"] == 1
    assert (root/("a"*32)/"chunk-0").exists()
    assert maintain(database, root, limits, True) == preview
    assert (root/("b"*32)/"chunk-0").read_bytes() == b"abc"
    assert (orphan/"unrecognized").exists() and not (orphan/"original").exists()
    assert maintain(database, root, limits, True)["files"] == 0
    with Session(engine) as db:
        assert db.get(AttachmentUpload, "d"*32).reserved_bytes == 3
    engine.dispose()


def test_execute_requires_matching_targets(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path/'missing.db').as_posix()}")
    monkeypatch.setattr(sys, "argv", ["maintain_attachments", "--execute"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2 and not (tmp_path/"missing.db").exists()

@pytest.mark.parametrize("operation", ["bind", "worker_finish"])
def test_cleanup_waits_for_concurrent_writer(tmp_path, operation):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    database = tmp_path / "race.db"
    root = tmp_path / "files"
    key = "a"*32
    folder = root / key
    folder.mkdir(parents=True)
    original = folder / "original"
    original.write_bytes(b"abc")
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Attachment(id=key, user_id="u", filename="f", size_bytes=3,
            sha256="0"*64, upload_status="uploaded", parse_status="ready",
            result_version=1, warnings=[], coverage={}, storage_key=key+"/original"))
        session.add(AttachmentUpload(attachment_id=key, user_id="u", client_upload_id="u",
            chunk_size=3, chunk_count=1, expires_at=1, reserved_bytes=0, state="uploaded", version=1))
        session.commit()
    engine.dispose()
    started = Event()
    def sweep():
        started.set()
        return maintain(database, root, AttachmentLimits(), True)
    with sqlite3.connect(database) as writer, ThreadPoolExecutor(1) as pool:
        writer.execute("UPDATE attachments SET updated_at='2000-01-01'")
        writer.commit()
        writer.execute("BEGIN IMMEDIATE")
        if operation == "bind":
            writer.execute("""INSERT INTO chat_message_attachments
                (id,message_id,attachment_id,result_version,ordinal,snapshot)
                VALUES ('link','message',?,1,0,'{}')""", (key,))
        else:
            writer.execute("UPDATE attachments SET result_version=2, updated_at=CURRENT_TIMESTAMP WHERE id=?", (key,))
        future = pool.submit(sweep)
        assert started.wait(2)
        writer.commit()
        assert future.result(timeout=10)["expired"] == 0
        assert original.read_bytes() == b"abc"
