"""Explicit live E2E worker: production execution plus synthetic-only provider observation."""
import json
import os
from pathlib import Path
import runpy
import sys
import time

import httpx
import openai

if os.environ.get('AI_CAREER_INTERVIEW_LIVE') != '1':
    raise RuntimeError('This worker requires explicit live E2E mode')
root = Path(os.environ['AI_CAREER_INTERVIEW_E2E_DIR']).resolve()
repo = Path(__file__).resolve().parents[2]
if not root.is_relative_to(repo/'frontend'/'test-results'):
    raise RuntimeError('Live E2E must use an isolated test-results directory')
if os.environ.get('DATABASE_URL') != f'sqlite+aiosqlite:///{(root/"interview.db").as_posix()}':
    raise RuntimeError('Unexpected live E2E database')
role = sys.argv[1]
if role not in ('runs', 'indexes'):
    raise RuntimeError('Unknown worker role')
calls = 0


async def sent(request):
    global calls
    calls += 1
    if calls > 30:
        raise RuntimeError('Live E2E provider request limit exceeded')
    request.extensions['probe_started'] = time.monotonic()


async def received(response):
    await response.aread()
    request = response.request
    record = {'stage': 'embedding' if request.url.path.endswith('/embeddings') else 'chat',
        'status':response.status_code, 'seconds':round(time.monotonic()-request.extensions['probe_started'],3)}
    try:
        body = json.loads(request.content)
        data = response.json()
        record.update(model=body.get('model'), usage=data.get('usage'))
        if record['stage'] == 'chat':
            # This entrypoint is used only with the synthetic acceptance fixture.
            record['choices'] = data.get('choices')
        else:
            record['input_count'] = len(body.get('input', []))
    except (ValueError, TypeError):
        record['decode_failed'] = True
    with (root/f'provider-{role}.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(record, ensure_ascii=False)+'\n')


class ObservedClient(openai.AsyncOpenAI):
    def __init__(self, *args, **kwargs):
        kwargs['http_client'] = httpx.AsyncClient(event_hooks={'request':[sent], 'response':[received]})
        super().__init__(*args, **kwargs)


openai.AsyncOpenAI = ObservedClient
runpy.run_module('app.worker' if role == 'runs' else 'app.workers.interview_indexes', run_name='__main__')
