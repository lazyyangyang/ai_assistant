"""Preview or apply local SQLite attachment retention from the backend directory."""
import argparse
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from sqlalchemy.engine import make_url

from app.config import get_settings


def maintain(database, root, limits, execute=False):
    database = database.resolve(strict=True)
    root = root.resolve(strict=True)
    if not root.is_dir() or root == Path(root.anchor) or database.is_relative_to(root):
        raise ValueError("附件目录不能是卷根目录或包含目标数据库")
    now = int(time.time())
    report = dict(expired=0, reserved_bytes_released=0, quota_repairs=0, files=0, bytes=0, missing_originals=0)
    mode = "rw" if execute else "ro"
    with closing(sqlite3.connect(f"{database.as_uri()}?mode={mode}", uri=True, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE" if execute else "BEGIN")
        has_interviews = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='interview_materials'").fetchone()
        interview_ids = {r[0] for r in db.execute("SELECT attachment_id FROM interview_materials")} if has_interviews else set()
        has_indexes = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='interview_indexes'").fetchone()
        index_busy = {r[0] for r in db.execute("SELECT attachment_id FROM interview_indexes WHERE status IN ('queued','building')")} if has_indexes else set()
        rows = db.execute("""SELECT a.id, a.size_bytes, a.storage_key,
            unixepoch(a.updated_at) AS updated, u.id AS upload_id, u.state, u.expires_at, u.reserved_bytes,
            EXISTS(SELECT 1 FROM chat_message_attachments m WHERE m.attachment_id=a.id) AS linked,
            EXISTS(SELECT 1 FROM attachment_jobs j WHERE j.attachment_id=a.id
                AND j.status IN ('running','queued')) AS busy
            FROM attachments a JOIN attachment_uploads u ON u.attachment_id=a.id""").fetchall()
        records = {r["id"]: r for r in rows}
        known = {r[0] for r in db.execute("SELECT id FROM attachments")}
        retired = set()
        for r in rows:
            expected = r["size_bytes"] if r["state"] in ("uploading", "verifying") else 0
            if r["reserved_bytes"] != expected and not (r["state"] == "uploading" and r["expires_at"] <= now):
                report["quota_repairs"] += 1
                if execute:
                    db.execute("UPDATE attachment_uploads SET reserved_bytes=? WHERE id=?", (expected, r["upload_id"]))
            expired = (r["state"] == "uploading" and r["expires_at"] <= now or
                       r["state"] in ("uploaded", "failed") and r["updated"] <= now - limits.unlinked_ttl_seconds)
            if r["storage_key"] and re.fullmatch("[0-9a-f]{32}", r["id"]) and not (
                    root / r["id"] / "original").is_file():
                report["missing_originals"] += 1
            if r["linked"] or r["busy"] or r["id"] in interview_ids or r["id"] in index_busy:
                continue
            if expired or r["state"] in ("canceled", "expired"):
                retired.add(r["id"])
                if expired:
                    report["expired"] += 1
                report["reserved_bytes_released"] += r["reserved_bytes"]
                if execute:
                    db.execute("""UPDATE attachment_uploads SET state=CASE WHEN state='canceled' THEN state ELSE 'expired' END,
                        reserved_bytes=0 WHERE id=?""", (r["upload_id"],))
                    db.execute("""UPDATE attachments SET deleted_at=coalesce(deleted_at, ?),
                        upload_status=CASE WHEN upload_status='canceled' THEN upload_status ELSE 'expired' END,
                        storage_key=NULL WHERE id=?""", (now, r["id"]))
                    db.execute("DELETE FROM attachment_chunks WHERE upload_id=?", (r["upload_id"],))
                    db.execute("DELETE FROM attachment_segments WHERE attachment_id=?", (r["id"],))
                    if has_indexes:
                        db.execute("DELETE FROM interview_index_chunks WHERE index_id IN (SELECT id FROM interview_indexes WHERE attachment_id=?)", (r['id'],))
                        db.execute("DELETE FROM interview_indexes WHERE attachment_id=?", (r['id'],))

        if execute:
            # Tombstones must survive an interrupted or unsuccessful filesystem cleanup.
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            known = {r[0] for r in db.execute("SELECT id FROM attachments")}
        protected = {r[0] for r in db.execute("""SELECT attachment_id FROM chat_message_attachments
            UNION SELECT attachment_id FROM attachment_jobs WHERE status IN ('running','queued')""")}
        if has_interviews:
            protected.update(r[0] for r in db.execute("SELECT attachment_id FROM interview_materials"))
        if has_indexes:
            protected.update(r[0] for r in db.execute("SELECT attachment_id FROM interview_indexes WHERE status IN ('queued','building')"))

        def remove(path):
            if path.is_symlink() or not path.is_file() or path.resolve() != path:
                return
            report["bytes"] += path.stat().st_size
            report["files"] += 1
            if execute:
                path.unlink()

        active = db.execute("SELECT 1 FROM attachment_uploads WHERE state='uploading' AND expires_at>? LIMIT 1",
                            (now,)).fetchone() is not None
        for entry in root.iterdir():
            if entry.is_symlink() or entry.resolve() != entry:
                continue
            if entry.is_file():
                if (not active and re.fullmatch(r"tmp[a-z0-9_]{8}\.staging", entry.name)
                        and entry.stat().st_mtime < now - limits.upload_ttl_seconds):
                    remove(entry)
                continue
            if not re.fullmatch("[0-9a-f]{32}", entry.name):
                continue
            row = records.get(entry.name)
            if entry.name in protected or (entry.name in known and row is None):
                continue
            orphan = entry.name not in known and entry.stat().st_mtime < now - limits.upload_ttl_seconds
            for path in entry.iterdir():
                if not re.fullmatch(r"original|chunk-[0-9]+|[0-9a-f]{32}\.staging", path.name):
                    continue
                stale_stage = (row and path.name.endswith(".staging") and
                               path.lstat().st_mtime < now - limits.upload_ttl_seconds)
                unlisted = (row and path.name.startswith("chunk-") and not db.execute(
                    "SELECT 1 FROM attachment_chunks WHERE upload_id=? AND storage_key=?",
                    (row["upload_id"], f"{entry.name}/{path.name}")).fetchone())
                if orphan or entry.name in retired or stale_stage or unlisted or (
                        row and row["state"] == "uploaded" and path.name.startswith("chunk-")):
                    remove(path)
            if execute and (orphan or entry.name in retired) and not any(entry.iterdir()):
                entry.rmdir()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm-database", type=Path)
    parser.add_argument("--confirm-root", type=Path)
    args = parser.parse_args()
    settings = get_settings()
    url = make_url(settings.database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.query:
        parser.error("仅支持明确的本地 SQLite 文件")
    database = Path(url.database).resolve()
    root = Path(settings.attachment_storage_root).resolve()
    if args.execute and (not args.confirm_database or args.confirm_database.resolve() != database or
                         not args.confirm_root or args.confirm_root.resolve() != root):
        parser.error("执行需要 --confirm-database 和 --confirm-root 与实际目标一致")
    print(json.dumps(dict(database=str(database), root=str(root), execute=args.execute,
                          **maintain(database, root, settings.attachment_limits, args.execute)), ensure_ascii=False))


if __name__ == "__main__":
    main()
