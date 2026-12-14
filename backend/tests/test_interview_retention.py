from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import AttachmentLimits
from app.models import Base
from app.models.attachment import Attachment, AttachmentUpload
from app.models.interview import InterviewMaterial
from scripts.maintain_attachments import maintain


def test_snapshot_reference_protects_old_original_during_maintenance(tmp_path):
    path = tmp_path / 'retention.db'
    root = tmp_path / 'files'
    aid = 'a' * 32
    (root / aid).mkdir(parents=True)
    original = root / aid / 'original'
    original.write_bytes(b'abc')
    engine = create_engine(f'sqlite:///{path.as_posix()}')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Attachment(id=aid, user_id='u', filename='a.md', size_bytes=3, sha256='a'*64,
            storage_key=f'{aid}/original', upload_status='uploaded', parse_status='ready', result_version=1,
            warnings=[], coverage={}, updated_at=datetime(2000, 1, 1)))
        db.add(AttachmentUpload(attachment_id=aid, user_id='u', client_upload_id='r', chunk_size=3,
            chunk_count=1, expires_at=1, reserved_bytes=0, state='uploaded', version=1))
        db.add(InterviewMaterial(snapshot_id='snapshot', attachment_id=aid, result_version=1))
        db.commit()
    engine.dispose()
    for execute in (False, True):
        result = maintain(path, root, AttachmentLimits(), execute)
        assert result['expired'] == result['files'] == 0
        assert original.read_bytes() == b'abc'
