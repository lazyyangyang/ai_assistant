"""Read-only analysis of isolated synthetic live E2E artifacts; never loads credentials."""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path


def unpack(row):
    result = dict(row)
    for key in ('payload', 'config', 'sources', 'input_json', 'structured_json'):
        if isinstance(result.get(key), str):
            result[key] = json.loads(result[key])
    return result


def distribution(values):
    values = sorted(values)
    return {'n':len(values), 'p50_seconds':values[math.ceil(len(values)*.5)-1] if values else None,
            'p95_seconds':values[math.ceil(len(values)*.95)-1] if values else None,
            'method':'nearest rank; descriptive small sample only'}


def summarize(root):
    raw = json.loads((root/'live-durable-results.json').read_text(encoding='utf-8'))
    data = {table:[unpack(row) for row in rows] for table,rows in raw.items()}
    runs = data['chat_runs']
    turns = sorted(data['interview_turns'], key=lambda t:t['payload']['turn_number'])
    snapshots = {s['id']:s for s in data['interview_snapshots']}
    indexes = {i['id']:i for i in data['interview_indexes']}
    chunks = {(c['index_id'],c['ordinal']):c for c in data['interview_index_chunks']}
    messages = {m['id']:m for m in data['chat_messages']}
    problems, questions = [], []
    evidence_count = citation_count = quote_count = 0
    for index in indexes.values():
        if index['status'] == 'ready' and index['chunk_count'] != sum(key[0] == index['id'] for key in chunks):
            problems.append({'check':'index_publication', 'index':index['id']})
    for turn in turns:
        p = turn['payload']
        snapshot = snapshots[turn['snapshot_id']]
        allowed = {m['attachment_id']:m['result_version'] for m in snapshot['payload']['materials']}
        for e in p['evidence']:
            evidence_count += 1
            chunk = chunks.get((e['index_id'], e['ordinal']))
            index = indexes.get(e['index_id'])
            valid = (index and chunk and index['user_id'] == snapshot['user_id']
                and index['attachment_id'] == e['attachment_id'] and index['status'] == 'ready'
                and allowed.get(e['attachment_id']) == e['result_version'] == index['result_version']
                and e['text'] == chunk['text'] and e['sources'] == chunk['sources']
                and e['text_hash'] == chunk['text_hash'] == hashlib.sha256(e['text'].encode()).hexdigest()
                and e['state'] == 'submitted')
            if not valid:
                problems.append({'check':'evidence_location_or_scope', 'turn':p['turn_number'], 'id':e['evidence_id']})
        if turn['status'] != 'completed':
            continue
        result = p['result']
        citation_count += len(result['evidence_ids'])
        if not set(result['evidence_ids']) <= {e['evidence_id'] for e in p['evidence']}:
            problems.append({'check':'citation_set', 'turn':p['turn_number']})
        if messages[p['question_id']]['content'] != result['question']:
            problems.append({'check':'persisted_question', 'turn':p['turn_number']})
        questions.append({'turn':p['turn_number'], 'focus':p['input']['focus'], 'question':result['question'],
            'kind':result['kind'], 'citation_count':len(result['evidence_ids']),
            'candidate_count':len(p['candidates']), 'selected_count':len(p['evidence']),
            'budget':p['budget']})
    completed_reports = [r for r in data['interview_reports'] if r['status'] == 'completed']
    report = completed_reports[0]['payload']['result'] if completed_reports else None
    if report:
        for item in report['items']:
            answer = messages.get(item['answer_id'])
            question = messages.get(item['question_id'])
            if (not answer or not question or answer['content'] != item['answer'] or answer['role'] != 'user'
                    or answer['session_id'] != question['session_id']):
                problems.append({'check':'report_answer_pair', 'question':item['question_id']})
            for span in item['spans']:
                quote_count += 1
                if item['answer'][span['start']:span['end']] != span['quote']:
                    problems.append({'check':'report_quote', 'question':item['question_id']})
    calls = []
    for path in root.glob('provider-*.jsonl'):
        calls.extend(json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line)
    usage = Counter()
    for call in calls:
        for key,value in (call.get('usage') or {}).items():
            if isinstance(value, int): usage[f"{call['stage']}.{key}"] += value
        reasoning = (call.get('usage') or {}).get('completion_tokens_details', {}).get('reasoning_tokens')
        if isinstance(reasoning, int): usage[f"{call['stage']}.reasoning_tokens"] += reasoning
    durations = [max(0,(datetime.fromisoformat(r['updated_at'])-datetime.fromisoformat(r['created_at'])).total_seconds()) for r in runs]
    summary = {'environment':json.loads((root/'environment.json').read_text()),
        'synthetic_only':True, 'runs':dict(Counter(r['status'] for r in runs)),
        'indexes':dict(Counter(i['status'] for i in indexes.values())),
        'turns':dict(Counter(t['status'] for t in turns)), 'questions':questions,
        'evidence_records_checked':evidence_count, 'citation_relations_checked':citation_count,
        'report_quotes_checked':quote_count, 'integrity_problems':problems,
        'report_coverage':report['coverage'] if report else None,
        'score_input_isolated':all(not {'resume','jd','evidence'} & set(json.loads(r['payload']['score_messages'][1]['content']))
            for r in data['interview_reports'] if 'score_messages' in r['payload']),
        'overall_score':report['overall_score'] if report else None,
        'sessions':dict(Counter(s['status'] for s in data['chat_sessions'])),
        'provider_call_statuses':dict(Counter(f"{c['stage']}.{c['status']}" for c in calls)),
        'chat_finish_reasons':dict(Counter(choice.get('finish_reason') for c in calls for choice in c.get('choices',[]))),
        'provider_latency':{stage:distribution([c['seconds'] for c in calls if c['stage']==stage]) for stage in ('embedding','chat')},
        'usage_provider_reported':dict(usage), 'run_latency':distribution(durations),
        'run_latency_note':'created_at to terminal updated_at, SQLite timestamps have one-second precision; includes queue',
        'cleanup':json.loads((root/'cleanup.json').read_text()),
        'limitations':['Not a frozen labeled recall dataset','Semantic support requires independent human review',
            'A single session is not a stable performance or capacity benchmark','No billing amount inferred from token usage']}
    summary['integrity_pass'] = (not problems and len(questions)==8 and report is not None
        and report['coverage']['questions']==8 and report['coverage']['answered']==8
        and all(r['status']=='succeeded' for r in runs) and summary['score_input_isolated']
        and len(completed_reports)==1 and all(s['status'].lower()=='completed' for s in data['chat_sessions']))
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    if not root.is_relative_to(Path(__file__).resolve().parents[2]/'frontend'/'test-results'):
        raise SystemExit('Only isolated test-results artifacts are supported')
    summary = summarize(root)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k:v for k,v in summary.items() if k not in ('questions','environment','cleanup')}, ensure_ascii=True))
