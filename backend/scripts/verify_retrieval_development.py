"""Synthetic retrieval development study; no database, parser, or authorization acceptance claims."""
import argparse
import asyncio
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import time

from app.config import get_settings
from app.services import interview_index as indexes, interview_retrieval as retrieval
from app.services.interview_preparation import canonical
from scripts.verify_embedding_provider import safe_failure


def hit(group, blocks):
    return any(any(s['segment_id']==group['segment_id'] and s['start']<=group['start']
        and s['end']>=group['end'] for s in block['sources']) for block in blocks)


def select(blocks, vector, scope, threshold, top_k):
    candidates = [dict(block, score=retrieval.cosine(vector, block['vector']))
                  for block in blocks if block['attachment_id'] in scope]
    candidates.sort(key=lambda b:(-b['score'],b['attachment_id'],b['ordinal']))
    selected, seen = [], set()
    for block in candidates:
        if block['score'] >= threshold and block['text_hash'] not in seen and len(selected)<top_k:
            selected.append(block)
            seen.add(block['text_hash'])
    return selected, candidates


async def verify(source, output, execute):
    raw = source.read_bytes()
    fixture = json.loads(raw)
    settings = get_settings()
    config = settings.interview_retrieval
    profile = indexes.profile(settings)
    all_blocks, segments, manifest = [], {}, []
    for doc in fixture['documents']:
        rows = []
        for ordinal, s in enumerate(doc['segments']):
            assert s['id'] not in segments
            segments[s['id']] = s['text']
            rows.append(dict(id=s['id'], ordinal=ordinal, page=None, section=f"合成段落 {ordinal+1}", text=s['text']))
        all_blocks.extend(dict(block, attachment_id=doc['id'], filename=doc['id']+'.txt', result_version=1)
                          for block in indexes.split_segments(rows, profile))
        manifest.append(dict(id=doc['id'], text_sha256=hashlib.sha256('\n'.join(r['text'] for r in rows).encode()).hexdigest(),
                             segments=rows))
    cases, queries = [], []
    for case in fixture['cases']:
        gold = []
        for segment, quote in case['gold']:
            text = segments[segment]
            assert text.count(quote) == 1, 'Gold must identify one exact source range'
            start = text.index(quote)
            gold.append(dict(segment_id=segment, quote=quote, start=start, end=start+len(quote)))
        query = dict(project=case['project'], focus=case['focus'], jd=None,
                     previous_question=case.get('previous_question'), answer=case.get('answer'), asked_topics=[])
        cases.append(case | {'gold':gold, 'query':query})
        queries.append(canonical(query))
    assert len(cases) == len({c['id'] for c in cases})
    result = {'dataset_version':fixture['version'], 'source_sha256':hashlib.sha256(raw).hexdigest(),
        'label_status':fixture['purpose'], 'synthetic_only':True, 'source_manifest':manifest,
        'model':config.embedding_model, 'dimensions':config.embedding_dimensions,
        'profile':{k:v for k,v in profile.items() if k!='endpoint'}, 'top_k':config.top_k,
        'production_min_score':config.min_score, 'block_count':len(all_blocks), 'calls':[], 'cases':[],
        'limitations':['Development set, not independent held-out evaluation',
            'Scope is fixture supplied; this script does not exercise database authorization or version invalidation',
            'Production splitter/embed/cosine/budget; selection loop reproduces current ranking rules',
            'Absent-query nonempty retrieval is not itself proof of hallucinated model output']}
    def save():
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    if not execute:
        print(json.dumps(dict(cases=len(cases), blocks=len(all_blocks), source_sha256=result['source_sha256'])))
        return True
    if output.exists():
        raise SystemExit('Output exists; preserve prior experiments')
    save()  # Freeze source ranges and hashes before any provider result exists.
    async def embed(stage, texts):
        vectors = []
        for start in range(0,len(texts),min(config.embedding_batch_size,10)):
            batch=texts[start:start+min(config.embedding_batch_size,10)]
            began=time.monotonic()
            values=await indexes.embed(batch,settings)
            indexes.validate_vectors(values,len(batch),config.embedding_dimensions)
            result['calls'].append(dict(stage=stage,count=len(batch),seconds=round(time.monotonic()-began,3)))
            vectors.extend(values)
            save()
        return vectors
    try:
        if not settings.embedding_provider_ready or not config.embedding_model or config.embedding_dimensions<=0:
            raise ValueError('Embedding configuration incomplete')
        vectors=await embed('source', [b['text'] for b in all_blocks])
        query_vectors=await embed('query',queries)
        for block, vector in zip(all_blocks,vectors): block['vector']=vector
        local=settings.model_copy(deep=True)
        local.interview_retrieval.model=config.model or settings.openai_model
        local.interview_retrieval.context_tokens=32000
        snapshot={'resume':{'content':'合成候选人，涉及订单、搜索及支付项目。'}, 'jd_context':None}
        for case, vector in zip(cases,query_vectors):
            selected, candidates=select(all_blocks,vector,case['scope'],config.min_score,config.top_k)
            evidence, excluded, _, budget=retrieval.budget(snapshot,case['query'],[],selected,
                'evidence_ready' if selected else 'no_evidence',local)
            before=sum(hit(g,selected) for g in case['gold'])
            after=sum(hit(g,evidence) for g in case['gold'])
            result['cases'].append(case | dict(gold_count=len(case['gold']), hits_before_budget=before,
                hits_after_budget=after, recall=after/len(case['gold']) if case['gold'] else None,
                top5=[{k:v for k,v in b.items() if k!='vector'} for b in selected],
                candidates=[dict(attachment_id=b['attachment_id'],ordinal=b['ordinal'],score=b['score']) for b in candidates],
                budget=budget, excluded_by_budget=excluded))
        by_group=defaultdict(list)
        for case in result['cases']:
            if case['recall'] is not None: by_group[case['category']].append(case['recall'])
        positive=[c for c in result['cases'] if c['gold_count']]
        result['baseline']=dict(positive_cases=len(positive), macro_recall=sum(c['recall'] for c in positive)/len(positive),
            micro_recall=sum(c['hits_after_budget'] for c in positive)/sum(c['gold_count'] for c in positive),
            gold_groups=sum(c['gold_count'] for c in positive), covered_groups=sum(c['hits_after_budget'] for c in positive),
            by_category={k:dict(n=len(v),macro_recall=sum(v)/len(v)) for k,v in by_group.items()},
            absent_cases=sum(not c['gold_count'] for c in result['cases']),
            absent_nonempty=sum(not c['gold_count'] and bool(c['top5']) for c in result['cases']),
            failed_case_ids=[c['id'] for c in positive if c['recall']<1])
        result['threshold_development_grid']=[]
        for threshold in (0.0,0.3,0.45,0.55,0.65):
            recalls, empty= [],0
            for case,vector in zip(cases,query_vectors):
                selected,_=select(all_blocks,vector,case['scope'],threshold,config.top_k)
                if case['gold']:
                    recalls.append(sum(hit(g,selected) for g in case['gold'])/len(case['gold']))
                elif not selected: empty+=1
            result['threshold_development_grid'].append(dict(threshold=threshold, macro_recall=sum(recalls)/len(recalls),absent_empty=empty))
        result['completed']=True
    except Exception as exc:
        result.update(safe_failure(exc),completed=False)
    save()
    print(json.dumps({k:v for k,v in result.items() if k in ('completed','baseline','threshold_development_grid','error_type')},ensure_ascii=True))
    return result['completed']


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    raise SystemExit(0 if asyncio.run(verify(args.source,args.output,args.execute)) else 1)
