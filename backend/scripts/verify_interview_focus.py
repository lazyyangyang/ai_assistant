"""Paired development comparison using frozen synthetic inputs, never real user material."""
import argparse
import asyncio
import copy
import hashlib
import json
from pathlib import Path
import time

from openai import AsyncOpenAI
from app.config import get_settings
from app.services import interview_retrieval as retrieval, interview_reports as reports
from scripts.verify_embedding_provider import safe_failure


async def verify(source, output, execute, score_only=False, score_repetitions=1):
    raw = source.read_bytes()
    artifact = json.loads(raw)
    turns = sorted((json.loads(t['payload']) for t in artifact['interview_turns']), key=lambda p:p['turn_number'])
    cases = {}
    for turn in turns:
        focus = turn['input']['focus']
        if focus in retrieval.FOCUS_RULES and focus not in cases:
            cases[focus] = turn
    if len(cases) != 5:
        raise SystemExit('Expected five dimensions in the synthetic fixture')
    settings = get_settings()
    model = settings.interview_retrieval.model or settings.openai_model
    result = {'synthetic_only':True, 'dataset':'development; previously inspected inputs, not held-out acceptance',
        'source_sha256':hashlib.sha256(raw).hexdigest(), 'model':model,
        'repetitions':0 if score_only else 3, 'score_repetitions':score_repetitions,
        'question_prompt':retrieval.PROMPT_VERSION, 'report_prompt':reports.PROMPT,
        'question_calls':[], 'score_calls':[], 'semantic_review':'pending; not double-human review'}
    def save():
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    if not execute:
        print(f'Preview: {0 if score_only else 30} question calls, {score_repetitions*2} scoring checks; synthetic input only.')
        return
    if output.exists():
        raise SystemExit('Output already exists; preserve prior experiments')
    async with AsyncOpenAI(api_key=settings.openai_api_key, base_url=settings.openai_base_url,
                           max_retries=0, timeout=90) as client:
        async def call(entry, messages, tokens):
            entry['input_sha256'] = hashlib.sha256(json.dumps(messages, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            started = time.monotonic()
            try:
                response = await client.chat.completions.create(model=model, messages=messages,
                    max_tokens=tokens, response_format={'type':'json_object'}, stream=False)
                entry.update(usage=response.usage.model_dump() if response.usage else None,
                    finish_reason=response.choices[0].finish_reason)
                if response.choices[0].finish_reason != 'stop':
                    raise ValueError('Incomplete output')
                entry['output'] = json.loads(response.choices[0].message.content)
            except Exception as exc:
                entry.update(safe_failure(exc))
            entry['seconds'] = round(time.monotonic()-started,3)
            print(json.dumps({k:v for k,v in entry.items() if k not in ('output','usage')}, ensure_ascii=True), flush=True)
            save()
        for repeat in range(0 if score_only else 3):
            for focus, payload in cases.items():
                original = copy.deepcopy(payload['messages'])
                data = json.loads(original[1]['content'])
                candidate = retrieval.messages_for({'resume':{'content':data['resume']}, 'jd_context':data['jd']},
                    data['query'], data['history'], data['evidence'], data['retrieval_state'])
                assert original[1] == candidate[1], 'Only system instructions may differ'
                for variant in (('baseline','candidate') if repeat % 2 == 0 else ('candidate','baseline')):
                    entry = {'repeat':repeat+1, 'focus':focus, 'variant':variant}
                    result['question_calls'].append(entry)
                    await call(entry, original if variant=='baseline' else candidate, 2048)
                    if 'output' in entry:
                        try:
                            retrieval.validate_result(payload, entry['output'])
                            entry['structure_valid'] = True
                        except Exception as exc:
                            entry.update(safe_failure(exc), structure_valid=False)
                    save()
        data = {'questions':[
            dict(question_id='q-mismatch', answer_id='a-mismatch', turn_number=1, dimension='tradeoffs',
                question='吞吐是如何测量的？', answer='我使用压测工具运行十分钟，记录每秒成功请求数。'),
            dict(question_id='q-aligned', answer_id='a-aligned', turn_number=2, dimension='ownership',
                question='你个人负责什么？', answer='我实现缓存读取接口，并编写集成测试。')],
            'resume':{'content':'合成资料'}, 'jd':None, 'evidence':[]}
        candidate, _ = reports.messages(data)
        baseline = copy.deepcopy(candidate)
        old_report = json.loads(artifact['interview_reports'][0]['payload'])
        baseline[0] = old_report['score_messages'][0]
        result['score_input'] = data
        for repeat in range(score_repetitions):
            pairs = [('baseline',baseline), ('candidate',candidate)]
            if repeat % 2: pairs.reverse()
            for variant, messages in pairs:
                entry = {'variant':variant, 'repeat':repeat+1}
                result['score_calls'].append(entry)
                await call(entry, messages, 4096)
                if 'output' in entry:
                    try:
                        entry['validated'] = reports.validate_scores(data, entry['output'])
                    except Exception as exc:
                        entry.update(safe_failure(exc))
                save()
    result['completed'] = True
    save()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--score-only', action='store_true')
    parser.add_argument('--score-repetitions', type=int, choices=(1,2,3), default=1)
    args = parser.parse_args()
    asyncio.run(verify(args.source, args.output, args.execute, args.score_only, args.score_repetitions))
