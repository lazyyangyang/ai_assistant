import sqlite3

import pytest
from alembic import command
from alembic.config import Config


def test_attachment_upgrade_and_rollback(tmp_path, monkeypatch):
    path = tmp_path / "attachments.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{path.as_posix()}")
    config = Config("alembic.ini")
    command.upgrade(config, "a013_chat_runs")
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO users(id, username, email, hashed_password) VALUES ('u','u','u@example.com','x')")
        db.execute("INSERT INTO resumes(id,user_id,version,title,content,is_active) VALUES ('r','u',1,'r','resume',1)")
        db.execute("INSERT INTO chat_sessions(id,user_id,agent_type,title,status,resume_id) VALUES ('s','u','JD','s','ACTIVE','r')")
        db.execute("INSERT INTO chat_messages(id,session_id,role,content) VALUES ('m','s','user','original')")
    command.upgrade(config, "head")
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA foreign_keys=ON")
        assert db.execute("SELECT count(*) FROM chat_message_attachments").fetchone() == (0,)
        db.execute("""INSERT INTO attachments(id,user_id,filename,size_bytes,sha256,upload_status,
                   parse_status,result_version,warnings,coverage)
                   VALUES ('a','u','resume.txt',1,'x','uploaded','ready',1,'[]','{}')""")
        db.execute("""INSERT INTO chat_message_attachments(id,message_id,attachment_id,result_version,ordinal,snapshot)
                   VALUES ('link','m','a',1,0,'{}')""")
        for record, request_id in [('req','client'), ('retry','client')]:
            sql = """INSERT INTO attachment_chat_requests(id,user_id,client_request_id,request_hash,
                     message_id,generation_status,context_usage) VALUES (?,'u',?,'x','m','ready','{}')"""
            if record == 'retry':
                with pytest.raises(sqlite3.IntegrityError):
                    db.execute(sql, (record, request_id))
            else:
                db.execute(sql, (record, request_id))
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    command.downgrade(config, "a013_chat_runs")
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT content FROM chat_messages").fetchall() == [('original',)]
        assert db.execute("SELECT content FROM resumes").fetchall() == [('resume',)]
        assert not db.execute("SELECT name FROM sqlite_master WHERE name='attachments'").fetchall()
