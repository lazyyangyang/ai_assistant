"""Run from backend with python -m app.workers.attachments."""
import asyncio
import json
import logging
import multiprocessing
import subprocess
import uuid
from pathlib import Path

from sqlalchemy.exc import OperationalError

from app.config import get_settings
from app.services.attachments import jobs, uploads
from app.services.attachments.doc_converter import convert_doc
from app.services.sqlite_errors import is_sqlite_busy
from app.workers.attachment_child import finalize, parse


async def run_doc(work, settings, store):
    from app.services.attachments.parsers import Result

    if not settings.attachment_doc_image:
        await jobs.finish(work, store, error="CONVERTER_UNAVAILABLE")
        return
    limits = settings.attachment_limits
    task = asyncio.create_task(asyncio.to_thread(
        convert_doc, store.original(work.attachment_id), settings.attachment_doc_image,
        timeout=limits.parse_timeout_seconds, max_bytes=limits.text_characters * 4))
    try:
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=jobs.LEASE_SECONDS / 3)
            if not done and not await jobs.heartbeat(work):
                return
        try:
            text = task.result()
        except ValueError:
            await jobs.finish(work, store, error="INVALID_FILE")
        except subprocess.TimeoutExpired:
            await jobs.finish(work, store, error="TASK_TIMEOUT")
        except (OSError, subprocess.CalledProcessError):
            await jobs.finish(work, store, error="CONVERSION_FAILED")
        else:
            result = Result(limits.text_characters)
            result.add(text, "DOC 转换正文")
            result.warn("仅提取文字，原文档布局、图像及嵌入对象未保留")
            await jobs.finish(work, store, parsed=dict(status="partial", segments=result.segments,
                coverage={"characters": result.characters}, warnings=result.warnings))
    finally:
        # A synchronous Docker CLI finishes its bounded cleanup even after lease loss.
        await asyncio.gather(task, return_exceptions=True)


async def run_one(settings, owner):
    work = await jobs.claim(owner)
    if not work:
        return False
    store = uploads.storage(settings)
    if work.kind == "parse" and Path(work.filename).suffix.lower() == ".doc":
        await run_doc(work, settings, store)
        return True
    context = multiprocessing.get_context("spawn")
    if work.kind == "parse":
        child = context.Process(target=parse, args=(str(store.root), store.minimum_free_bytes,
            settings.attachment_limits, work.attachment_id, work.token, Path(work.filename).suffix.lower()))
    else:
        child = context.Process(target=finalize, args=(str(store.root), store.minimum_free_bytes,
            settings.attachment_limits.worker_memory_bytes, work.attachment_id, work.token,
            work.chunk_count, work.size, work.sha256))
    loop = asyncio.get_running_loop()
    try:
        child.start()
        deadline = loop.time() + settings.attachment_limits.parse_timeout_seconds
        next_heartbeat = loop.time() + jobs.LEASE_SECONDS / 3
        error = None
        while child.is_alive():
            if loop.time() >= deadline:
                error = "TASK_TIMEOUT"
                break
            if loop.time() >= next_heartbeat:
                if not await jobs.heartbeat(work):
                    return True
                next_heartbeat = loop.time() + jobs.LEASE_SECONDS / 3
            await asyncio.sleep(0.1)
        if not error and child.exitcode not in (0, 10):
            error = "INVALID_FILE" if child.exitcode == 2 else "WORKER_FAILURE"
        parsed = None
        if work.kind == "parse" and not error:
            def read_result():
                with store.staged_original(work.attachment_id, work.token).open(encoding="utf-8") as stream:
                    return json.load(stream)
            parsed = await asyncio.to_thread(read_result)
        committed = await jobs.finish(work, store, error, existing=child.exitcode == 10, parsed=parsed)
        if committed and work.kind == "finalize":
            await asyncio.to_thread(store.discard_chunks, work.attachment_id)
    finally:
        if child.pid is not None:
            if child.is_alive():
                child.kill()
            await asyncio.to_thread(child.join)
        child.close()
        store.staged_original(work.attachment_id, work.token).unlink(missing_ok=True)
    return True


async def main():
    settings = get_settings()
    if not settings.chat_attachments_enabled:
        raise SystemExit("CHAT_ATTACHMENTS_ENABLED is disabled")
    owner = uuid.uuid4().hex
    while True:
        try:
            if await run_one(settings, owner):
                continue
        except OperationalError as exc:
            if not is_sqlite_busy(exc):
                raise
        except OSError:
            logging.warning("Attachment worker storage/process unavailable; lease recovery will retry")
        await asyncio.sleep(1)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
