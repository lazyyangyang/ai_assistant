"""Lease and commit finalize jobs in short, serialized transactions."""
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import and_, insert, or_, select

from app.models.attachment import Attachment, AttachmentJob, AttachmentSegment, AttachmentUpload
from app.services.attachments.uploads import MEDIA_TYPES, transaction


LEASE_SECONDS = 30
MAX_ATTEMPTS = 4  # Initial attempt plus three retries.


@dataclass(frozen=True)
class Claim:
    kind: str
    filename: str
    job_id: str
    attachment_id: str
    generation: int
    token: str
    chunk_count: int
    size: int
    sha256: str


def eligible():
    return select(AttachmentJob, AttachmentUpload, Attachment).join(
        AttachmentUpload, AttachmentUpload.attachment_id == AttachmentJob.attachment_id
    ).join(Attachment, Attachment.id == AttachmentUpload.attachment_id).where(
        AttachmentJob.generation == AttachmentUpload.version, Attachment.deleted_at.is_(None),
        or_(and_(AttachmentJob.kind == "finalize", AttachmentUpload.state == "verifying"),
            and_(AttachmentJob.kind == "parse", AttachmentUpload.state == "uploaded",
                 Attachment.parse_status.in_(("queued", "processing")))))


def fail(job, upload, attachment, reason):
    job.status = "failed"
    if job.kind == "parse":
        attachment.parse_status = "failed"
    else:
        upload.state = attachment.upload_status = "failed"
    job.error = reason
    upload.reserved_bytes = 0
    attachment.warnings = [reason]


async def claim(owner):
    async with transaction() as db:
        now = int(time.time())
        row = (await db.execute(eligible().where(or_(
            AttachmentJob.status == "queued", and_(AttachmentJob.status == "running",
                                                  AttachmentJob.lease_until <= now)
        )).order_by(AttachmentJob.created_at, AttachmentJob.id).limit(1))).first()
        if not row:
            return None
        job, upload, attachment = row
        if job.attempt >= MAX_ATTEMPTS:
            fail(job, upload, attachment, "LEASE_RETRIES_EXHAUSTED")
            job.lease_owner = job.lease_token = job.lease_until = None
            return None
        job.attempt += 1
        job.lease_owner = owner
        job.lease_token = uuid.uuid4().hex
        job.status = "running"
        job.heartbeat = now
        job.lease_until = now + LEASE_SECONDS
        if job.kind == "parse":
            attachment.parse_status = "processing"
        return Claim(job.kind, attachment.filename, job.id, attachment.id, job.generation, job.lease_token,
                     upload.chunk_count, attachment.size_bytes, attachment.sha256)


async def current(db, work):
    return (await db.execute(eligible().where(
        AttachmentJob.id == work.job_id, AttachmentJob.generation == work.generation,
        AttachmentJob.status == "running", AttachmentJob.lease_token == work.token,
        AttachmentJob.lease_until > int(time.time())))).first()


async def heartbeat(work):
    async with transaction() as db:
        row = await current(db, work)
        if not row:
            return False
        job = row[0]
        job.heartbeat = int(time.time())
        job.lease_until = job.heartbeat + LEASE_SECONDS
        return True


async def finish(work, store, error=None, existing=False, parsed=None):
    async with transaction() as db:
        row = await current(db, work)
        if not row:
            return False
        job, upload, attachment = row
        job.lease_owner = job.lease_token = job.lease_until = None
        job.error = error
        if error:
            if error == "INVALID_FILE" or job.attempt >= MAX_ATTEMPTS:
                fail(job, upload, attachment, error)
            else:
                job.status = "queued"
                if work.kind == "parse":
                    attachment.parse_status = "queued"
            return False
        if work.kind == "parse":
            attachment.warnings = parsed["warnings"]
            attachment.coverage = parsed["coverage"]
            attachment.parse_status = parsed["status"]
            attachment.result_version = work.generation
            if parsed["status"] == "failed":
                job.status = "failed"
                job.error = "INVALID_FILE"
                return False
            attachment.detected_media_type = MEDIA_TYPES[Path(work.filename).suffix.lower()[1:]]
            rows = [dict(attachment_id=work.attachment_id, result_version=work.generation,
                         ordinal=i, token_estimate=len(s["text"].encode("utf-8")), warnings=[], **s)
                    for i, s in enumerate(parsed["segments"])]
            if rows:
                await db.execute(insert(AttachmentSegment), rows)
            job.status = "succeeded"
            return True
        attachment.storage_key = (f"{attachment.id}/original" if existing else
                                  store.publish_original(attachment.id, work.token))
        attachment.upload_status = upload.state = "uploaded"
        upload.reserved_bytes = 0
        attachment.parse_status = "queued"
        job.status = "succeeded"
        db.add(AttachmentJob(attachment_id=attachment.id, generation=work.generation,
                             kind="parse", status="queued", attempt=0))
        return True
