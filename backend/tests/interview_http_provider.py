"""Local HTTP provider fixture. This is NOT a real embedding/LLM quality test."""
import asyncio
import json
import os
import time
from pathlib import Path
from fastapi import FastAPI, Request

app = FastAPI()
root = Path(os.environ['AI_CAREER_INTERVIEW_E2E_DIR'])


@app.get('/health')
async def health():
    return {'fixture': True}


@app.post('/v1/embeddings')
async def embeddings(request: Request):
    body = await request.json()
    return {'object':'list', 'model':body['model'], 'data':[
        {'object':'embedding', 'index':i, 'embedding':[1.0]+[0.0]*7} for i, _ in enumerate(body['input'])],
        'usage':{'prompt_tokens':1, 'total_tokens':1}}


@app.post('/v1/chat/completions')
async def completion(request: Request):
    body = await request.json()
    data = json.loads(body['messages'][1]['content'])
    control = root/'provider-control.json'
    mode = json.loads(control.read_text()) if control.exists() else {}
    with (root/'provider-calls.jsonl').open('a', encoding='utf-8') as log:
        log.write(json.dumps({'stage':data.get('stage','question'), 'time':time.time()})+'\n')
    await asyncio.sleep(mode.get('delay', 0))
    if data.get('stage') == 'score':
        result = {'items':[dict(question_id=q['question_id'], answer_id=q['answer_id'], status='assessed', score=6,
            reason='模拟评分：回答描述了具体实践。', spans=[dict(start=0, end=len(q['answer']), quote=q['answer'])]) for q in data['questions']]}
    elif data.get('stage') == 'advice':
        result = {'suggestions':[dict(question_id=e['question_id'], evidence_ids=[e['evidence_id']],
            advice='模拟建议：核对团队资料与自己的职责。') for e in data['evidence'][:1]]}
    else:
        state = data['retrieval_state']
        kind = 'introduction' if state == 'retrieval_skipped_introduction' else 'grounded' if data['evidence'] else 'open'
        result = {'question':f"模拟第 {len(data.get('history', []))+1} 题：请说明本项目中你的具体实践与验证过程？",
                  'kind':kind, 'evidence_ids':[data['evidence'][0]['evidence_id']] if kind == 'grounded' else []}
    if mode.get('invalid'):
        result = {'unexpected':'invalid fixture output'}
    return {'id':'fixture', 'object':'chat.completion', 'created':int(time.time()), 'model':body['model'],
            'choices':[{'index':0, 'message':{'role':'assistant','content':json.dumps(result,ensure_ascii=False)}, 'finish_reason':'stop'}],
            'usage':{'prompt_tokens':1,'completion_tokens':1,'total_tokens':2}}
