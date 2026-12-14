"""Kill a real worker during merge, publish, parse or commit and verify lease recovery."""
import hashlib
import os
import sqlite3
import subprocess
import sys
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import Base
from app.models.attachment import Attachment, AttachmentJob, AttachmentUpload


@pytest.mark.parametrize("phase", ["merge", "published", "parse", "parse_commit"])
def test_restart_after_worker_crash(tmp_path, phase):
    database = tmp_path / "crash.db"
    root = tmp_path / "attachments"
    key = "a" * 32
    folder = root / key
    folder.mkdir(parents=True)
    contents = "崩溃恢复末段".encode()
    (folder / "chunk-0").write_bytes(contents)
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Attachment(id=key, user_id="test", filename="sample.txt", size_bytes=len(contents),
            sha256=hashlib.sha256(contents).hexdigest(), upload_status="verifying", parse_status="pending",
            result_version=0, warnings=[], coverage={}))
        db.add(AttachmentUpload(attachment_id=key, user_id="test", client_upload_id="test", chunk_size=64,
            chunk_count=1, expires_at=int(time.time())+600, reserved_bytes=len(contents), state="verifying", version=1))
        db.add(AttachmentJob(attachment_id=key, kind="finalize", generation=1, status="queued", attempt=0))
        db.commit()
    engine.dispose()
    env = dict(os.environ, DATABASE_URL=f"sqlite+aiosqlite:///{database.as_posix()}",
               ATTACHMENT_STORAGE_ROOT=str(root), CHAT_ATTACHMENTS_ENABLED="true")
    common = """
import asyncio
from app.workers.attachments import run_one
from app.config import get_settings
from app.services.attachments import jobs
jobs.LEASE_SECONDS = 6
"""
    barrier = tmp_path / "published"
    script = common + """
from app.services.attachments.storage import AttachmentStorage
from pathlib import Path
import sys, time
publish = AttachmentStorage.publish_original
def pause_after_publish(self, key, token):
    publish(self, key, token)
    Path(sys.argv[1]).touch()
    time.sleep(90)
AttachmentStorage.publish_original = pause_after_publish
asyncio.run(run_one(get_settings(), "first"))
"""
    if phase == "parse_commit":
        script = common + """
from pathlib import Path
from sqlalchemy import event
from sqlalchemy.orm import Session
import sys, time

async def stop_at_parse_commit():
    assert await run_one(get_settings(), "first")
    @event.listens_for(Session, "do_orm_execute")
    def mark(state):
        if state.is_insert and state.statement.table.name == "attachment_segments":
            state.session.info["inserted_segments"] = True
    @event.listens_for(Session, "before_commit")
    def pause(db):
        if db.info.get("inserted_segments"):
            Path(sys.argv[1]).touch()
            time.sleep(90)
    await run_one(get_settings(), "first")
asyncio.run(stop_at_parse_commit())
"""
    if phase in ("merge", "parse"):
        (tmp_path / "fault_child.py").write_text("""
import os, time
from pathlib import Path
from app.workers import attachment_child
from app.services.attachments.storage import AttachmentStorage

def pause():
    Path(os.environ["CRASH_BARRIER"]).touch()
    time.sleep(90)

def finalize(*args):
    blocks = AttachmentStorage._blocks
    def stalled(self, path):
        for block in blocks(self, path):
            yield block
            pause()
    AttachmentStorage._blocks = stalled
    attachment_child.finalize(*args)

def parse(*args):
    from app.services.attachments.parsers import Result
    add = Result.add
    def stalled(self, *args, **kwargs):
        add(self, *args, **kwargs)
        pause()
    Result.add = stalled
    attachment_child.parse(*args)
""", encoding="utf-8")
        env.update(CRASH_BARRIER=str(barrier), PYTHONPATH=str(tmp_path) + os.pathsep + env.get("PYTHONPATH", ""))
        script = common + """
import fault_child
from app.workers import attachments
"""
        if phase == "merge":
            script += "attachments.finalize = fault_child.finalize\n"
        else:
            script += 'asyncio.run(run_one(get_settings(), "first"))\nattachments.parse = fault_child.parse\n'
        script += 'asyncio.run(run_one(get_settings(), "first"))'
    process = subprocess.Popen([sys.executable, "-c", script, str(barrier)], env=env)
    try:
        deadline = time.monotonic()+45
        while not barrier.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(.1)
        assert barrier.exists(), f"first worker did not reach {phase}"
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)
    with sqlite3.connect(database) as db:
        lease = db.execute("SELECT lease_until FROM attachment_jobs WHERE status='running'").fetchone()[0]
    claimed_at = tmp_path / "claimed-at"
    restart = common + """
import sys, time
from pathlib import Path
claim = jobs.claim
async def record_claim(owner):
    work = await claim(owner)
    if work and not Path(sys.argv[2]).exists():
        Path(sys.argv[2]).write_text(str(time.time()))
    return work
jobs.claim = record_claim

async def recover():
    while not await run_one(get_settings(), "replacement"):
        await asyncio.sleep(.2)
    if sys.argv[1] in ("published", "merge"):
        assert await run_one(get_settings(), "replacement")
asyncio.run(recover())
"""
    subprocess.run([sys.executable, "-c", restart, phase, str(claimed_at)], env=env, check=True, timeout=45)
    assert lease <= float(claimed_at.read_text()) <= lease + .4
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT upload_status,parse_status FROM attachments").fetchone() == ("uploaded","ready")
        assert db.execute("SELECT text FROM attachment_segments").fetchone() == (contents.decode(),)
        kind = "parse" if phase.startswith("parse") else "finalize"
        assert db.execute("SELECT attempt FROM attachment_jobs WHERE kind=?", (kind,)).fetchone() == (2,)
    assert (folder / "original").read_bytes() == contents
