"""Bounded synthetic missing-detail and scoring-repeat study; no database writes."""
import argparse
import asyncio
import hashlib
import json
import statistics
import time
from collections import Counter
from pathlib import Path

from openai import AsyncOpenAI
from app.config import get_settings
from app.services import interview_retrieval as retrieval, interview_reports as reports
from app.services.interview_preparation import canonical
from scripts.verify_embedding_provider import safe_failure
from scripts.verify_retrieval_development import verify as verify_retrieval


async def verify(fixture_path, corpus_path, output_dir, execute, score_only=False, replay_retrieval=None):
    raw, corpus_raw = fixture_path.read_bytes(), corpus_path.read_bytes()
    fixture, corpus = json.loads(raw), json.loads(corpus_raw)
    cases = [c for c in corpus['cases'] if c['id'] in fixture['positive_ids']]
    assert len(cases) == len(fixture['positive_ids']) == 8
    missing = [c | dict(category='missing_detail', focus='架构与技术选择',
        previous_question=c['topic']+'？', answer='这部分我还没有介绍。', gold=[])
        for c in fixture['missing_details']]
    study = dict(version=fixture['version'], purpose=fixture['purpose'],
                 documents=corpus['documents'], cases=cases + missing)
    if not execute:
        print(f'Preview: question calls={0 if score_only else 16}; score calls={0 if replay_retrieval else 5}; synthetic only.')
        return True
    if score_only and replay_retrieval:
        raise ValueError('Choose score-only or question replay, not both')
    output_dir.mkdir(parents=True, exist_ok=False)
    source = output_dir/'retrieval-input.json'
    source.write_text(json.dumps(study, ensure_ascii=False, indent=2), encoding='utf-8')
    retrieved = {'cases':[]}
    if replay_retrieval:
        retrieved = json.loads(replay_retrieval.read_text(encoding='utf-8'))
        if retrieved['source_sha256'] != hashlib.sha256(source.read_bytes()).hexdigest():
            raise ValueError('Replay must use the exact frozen retrieval input')
    elif not score_only:
        if not await verify_retrieval(source, output_dir/'retrieval-results.json', True):
            return False
        retrieved = json.loads((output_dir/'retrieval-results.json').read_text(encoding='utf-8'))
    settings = get_settings().model_copy(deep=True)
    model = settings.interview_retrieval.model or settings.openai_model
    settings.interview_retrieval.model = model
    settings.interview_retrieval.context_tokens = 32000
    settings.interview_retrieval.output_tokens = 4096
    result = dict(synthetic_only=True, fixture_sha256=hashlib.sha256(raw).hexdigest(),
        corpus_sha256=hashlib.sha256(corpus_raw).hexdigest(), model=model,
        question_prompt=retrieval.PROMPT_VERSION, score_prompt=reports.PROMPT,
        provider_parameters={'temperature':'provider default', 'seed':None, 'sdk_retries':0},
        replay_retrieval_sha256=hashlib.sha256(replay_retrieval.read_bytes()).hexdigest() if replay_retrieval else None,
        semantic_review='pending; assistant authored development set, not double-human review',
        question_calls=[], score_calls=[], completed=False)
    path = output_dir/'generation-results.json'
    def save():
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    save()
    async with AsyncOpenAI(api_key=settings.openai_api_key, base_url=settings.openai_base_url,
                           timeout=90, max_retries=0) as client:
        async def call(entry, messages, tokens):
            entry.update(input_sha256=hashlib.sha256(canonical(messages).encode()).hexdigest(), messages=messages)
            save()  # Persist the input before calling, including failed attempts.
            started = time.monotonic()
            try:
                response = await client.chat.completions.create(model=model, messages=messages,
                    max_tokens=tokens, response_format={'type':'json_object'}, stream=False)
                entry.update(finish_reason=response.choices[0].finish_reason,
                    usage=response.usage.model_dump() if response.usage else None)
                entry['raw_content'] = response.choices[0].message.content
                if response.choices[0].finish_reason != 'stop':
                    raise ValueError('Incomplete output')
                entry['output'] = json.loads(entry['raw_content'])
            except Exception as exc:
                entry.update(safe_failure(exc))
            entry['seconds'] = round(time.monotonic()-started, 3)
            save()
        for i, case in enumerate(c for c in retrieved['cases'] if c['category']=='missing_detail'):
            snapshot = {'resume':{'content':'合成候选人参与'+case['project']+'项目，具体个人职责待澄清。'}, 'jd_context':None}
            for arm in (('retrieved','empty') if i%2==0 else ('empty','retrieved')):
                state = 'evidence_ready' if arm=='retrieved' else 'no_evidence'
                blocks = case['top5'] if arm=='retrieved' else []
                evidence, _, _, _ = retrieval.budget(snapshot, case['query'], [], blocks, state, settings)
                for j, e in enumerate(evidence):
                    e.update(evidence_id=f"{case['id']}-e{j}", state='submitted')
                messages = retrieval.messages_for(snapshot, case['query'], [], evidence, state)
                entry = dict(case_id=case['id'], arm=arm, missing_fact=case['missing_fact'])
                result['question_calls'].append(entry)
                await call(entry, messages, 4096)
                if 'output' in entry:
                    try:
                        retrieval.validate_result({'retrieval_state':state, 'evidence':evidence}, entry['output'])
                        entry['structure_valid'] = True
                    except Exception as exc:
                        entry.update(safe_failure(exc), structure_valid=False)
                save()
                print(f"question {case['id']} {arm}: valid={entry.get('structure_valid',False)}", flush=True)
        questions = [{k:v for k,v in q.items() if k!='label_note'} for q in fixture['score_questions']]
        data = dict(questions=questions, evidence=[], resume={'content':'合成'}, jd=None)
        messages, _ = reports.messages(data)
        result['score_input'] = data
        for repeat in range(1,1 if replay_retrieval else 6):
            entry = dict(repeat=repeat)
            result['score_calls'].append(entry)
            await call(entry, messages, 8192)
            if 'output' in entry:
                try:
                    entry['validated'] = reports.validate_scores(data, entry['output'])
                except Exception as exc:
                    entry.update(safe_failure(exc))
            save()
            print(f"score repeat {repeat}: valid={'validated' in entry}", flush=True)
    summary = []
    for q in questions:
        values = [next(i for i in c['validated'] if i['question_id']==q['question_id'])
                  for c in result['score_calls'] if 'validated' in c]
        scores = [i['score'] for i in values if i['score'] is not None]
        states = Counter((i['status'], i['score']) for i in values)
        summary.append(dict(question_id=q['question_id'], valid_repetitions=len(values),
            statuses=[i['status'] for i in values], scores=[i['score'] for i in values],
            numeric_range=max(scores)-min(scores) if scores else None,
            numeric_population_stdev=statistics.pstdev(scores) if scores else None,
            joint_mode_agreement=max(states.values())/len(values) if values else None))
    result.update(completed=True, score_summary=summary,
        structural_success=all(c.get('structure_valid') for c in result['question_calls'])
        and all('validated' in c for c in result['score_calls']))
    save()
    print(json.dumps({'completed':True, 'structural_success':result['structural_success'], 'score_summary':summary}, ensure_ascii=True))
    return result['structural_success']


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture', type=Path, required=True)
    parser.add_argument('--corpus', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--score-only', action='store_true')
    parser.add_argument('--replay-retrieval', type=Path)
    args = parser.parse_args()
    raise SystemExit(0 if asyncio.run(verify(args.fixture, args.corpus, args.output_dir, args.execute,
                                           args.score_only, args.replay_retrieval)) else 1)
