"""Isolated Windows API + three production workers + Redis, HTTP model fixtures."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

repo = Path(__file__).resolve().parents[2]
root = Path(os.environ['AI_CAREER_INTERVIEW_E2E_DIR']).resolve()
if not root.is_relative_to(repo/'frontend'/'test-results') or root.exists():
    raise RuntimeError('A fresh isolated frontend/test-results directory is required')
root.mkdir(parents=True)
live = os.environ.get('AI_CAREER_INTERVIEW_LIVE') == '1'
live_settings = None
if live:
    from app.config import Settings
    live_settings = Settings(_env_file=repo/'backend'/'.env')
    if not (live_settings.openai_api_key and live_settings.embedding_provider_ready
            and live_settings.interview_retrieval.embedding_model
            and live_settings.interview_retrieval.embedding_dimensions > 0):
        raise RuntimeError('Live provider configuration is incomplete')


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


redis_port, provider_port = port(), port()
os.environ.update(DATABASE_URL=f'sqlite+aiosqlite:///{(root/"interview.db").as_posix()}',
    OPENAI_API_KEY='isolated-fixture-only', OPENAI_BASE_URL=f'http://127.0.0.1:{provider_port}/v1',
    EMBEDDING_BASE_URL='', EMBEDDING_API_KEY='',
    OPENAI_MODEL='http-fixture', JWT_SECRET='isolated-test-secret-not-production', REFRESH_COOKIE_SECURE='false',
    INTERVIEW_PROJECT_ENABLED='true', INTERVIEW_INDEX_ENABLED='true', INTERVIEW_RUNS_ENABLED='true', INTERVIEW_REPORTS_ENABLED='true',
    CHAT_RUNS_ENABLED='true', CHAT_ATTACHMENTS_ENABLED='true', ATTACHMENT_STORAGE_ROOT=str(root/'attachments'),
    REDIS_URL=f'redis://127.0.0.1:{redis_port}/0', RUN_ENVIRONMENT=root.name, RUN_LEASE_SECONDS='30', RUN_SNAPSHOT_SECONDS='1',
    INTERVIEW_RETRIEVAL=json.dumps({'model':'http-fixture','context_tokens':64000,'output_tokens':4096,
        'embedding_model':'http-fixture-vector','embedding_dimensions':8, 'timeout_seconds':30}),
    AUTH_ALLOWED_ORIGINS=json.dumps([f'http://127.0.0.1:{os.environ["E2E_FRONT_PORT"]}']))

if live:
    # Explicit live-only request budget; not a claim about the provider's maximum context.
    profile = live_settings.interview_retrieval.model_dump() | {
        'model': live_settings.interview_retrieval.model or live_settings.openai_model,
        'context_tokens': 32000, 'output_tokens': 8192, 'timeout_seconds': 90,
    }
    os.environ.update(OPENAI_API_KEY=live_settings.openai_api_key,
        OPENAI_BASE_URL=live_settings.openai_base_url, OPENAI_MODEL=live_settings.openai_model,
        EMBEDDING_BASE_URL=live_settings.embedding_endpoint, EMBEDDING_API_KEY=live_settings.embedding_key,
        INTERVIEW_RETRIEVAL=json.dumps(profile))
    del live_settings

from app.main import app
from app.database import engine
from app.config import get_settings
from fastapi import Request

processes, logs = {}, []
commands = {
    'redis':[str(repo/'.local/redis-validation/bin74/Redis-7.4.11-Windows-x64-msys2/redis-server.exe'),
        '--bind','127.0.0.1','--port',str(redis_port),'--save','','--appendonly','no','--dir',str(root)],
    'provider':[sys.executable,'-m','uvicorn','tests.interview_http_provider:app','--host','127.0.0.1','--port',str(provider_port),'--no-access-log'],
    'attachments':[sys.executable,'-m','app.workers.attachments'],
    'indexes':[sys.executable,'-m','app.workers.interview_indexes'],
    'runs':[sys.executable,'-m','app.worker'],
}
if live:
    commands['indexes'] = [sys.executable, '-m', 'tests.interview_live_worker', 'indexes']
    commands['runs'] = [sys.executable, '-m', 'tests.interview_live_worker', 'runs']


def start(name):
    stream = (root/f'{name}.log').open('ab'); logs.append(stream)
    processes[name] = subprocess.Popen(commands[name], cwd=repo/'backend', env=os.environ.copy(),
        stdout=stream, stderr=subprocess.STDOUT, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))


async def stop(name):
    child = processes.get(name)
    if child and child.poll() is None:
        if os.name == 'nt':
            await asyncio.to_thread(subprocess.run, ['taskkill','/PID',str(child.pid),'/T','/F'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW, check=False)
        else:
            child.terminate()
        await asyncio.to_thread(child.wait, 10)


def export_live_results():
    if not live or not (root/'interview.db').exists():
        return
    import sqlite3
    data = {}
    with sqlite3.connect(f'file:{(root/"interview.db").as_posix()}?mode=ro', uri=True) as conn:
        conn.row_factory = sqlite3.Row
        for table in ('chat_sessions', 'chat_runs', 'chat_messages', 'interview_snapshots',
                      'interview_turns', 'interview_reports', 'interview_indexes'):
            data[table] = [dict(row) for row in conn.execute(f'SELECT * FROM {table}')]
        data['interview_index_chunks'] = [dict(row) for row in conn.execute(
            'SELECT id,index_id,ordinal,text,text_hash,sources FROM interview_index_chunks')]
    (root/'live-durable-results.json').write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


@asynccontextmanager
async def lifespan(_):
    import httpx
    from redis.asyncio import Redis
    try:
        migration = await asyncio.create_subprocess_exec(sys.executable,'-m','alembic','upgrade','head',
            cwd=repo/'backend', stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, error = await migration.communicate()
        if migration.returncode:
            raise RuntimeError(error.decode(errors='replace'))
        start('redis')
        if not live: start('provider')
        async with Redis.from_url(os.environ['REDIS_URL']) as redis, httpx.AsyncClient() as client:
            for _ in range(80):
                try:
                    await redis.ping()
                    if not live:
                        (await client.get(f'http://127.0.0.1:{provider_port}/health')).raise_for_status()
                    break
                except Exception:
                    await asyncio.sleep(.25)
            else:
                raise RuntimeError('Isolated dependencies did not become ready')
        for name in ('attachments','indexes','runs'): start(name)
        (root/'environment.json').write_text(json.dumps({'database':str(root/'interview.db'),
            'redis_port':redis_port,'provider_port':None if live else provider_port,
            'model':os.environ['OPENAI_MODEL'] if live else 'HTTP fixture, not real LLM',
            'live':live, 'retrieval_profile':json.loads(os.environ['INTERVIEW_RETRIEVAL']),
            'pids':{name:p.pid for name,p in processes.items()}},indent=2), encoding='utf-8')
        yield
    finally:
        for name in reversed(list(processes)): await stop(name)
        export_live_results()
        for stream in logs: stream.close()
        await engine.dispose()


app.router.lifespan_context = lifespan


@app.get('/api/e2e/interview')
async def isolated():
    return {'isolated':True, 'children':{k:p.poll() for k,p in processes.items()}}


@app.post('/api/e2e/interview/control')
async def control(request: Request):
    body = await request.json()
    if body.get('shutdown'):
        for name in reversed(list(processes)): await stop(name)
        export_live_results()
        (root/'cleanup.json').write_text(json.dumps({k:{'pid':p.pid,'returncode':p.poll()} for k,p in processes.items()},indent=2),encoding='utf-8')
        return {'stopped':True}
    if body.get('restart') in ('runs','redis'):
        name = body['restart']; await stop(name); start(name)
    if body.get('stop') in ('runs','redis'): await stop(body['stop'])
    if body.get('start') in ('runs','redis'):
        name = body['start']
        if processes[name].poll() is not None: start(name)
    if 'provider' in body:
        (root/'provider-control.json').write_text(json.dumps(body['provider']), encoding='utf-8')
    if 'enabled' in body:
        enabled = bool(body['enabled'])
        # API only gate; existing worker settings and historical tables remain intact.
        app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(update={
            'interview_runs_enabled':enabled,'interview_reports_enabled':enabled})
    return {'ok':True}
