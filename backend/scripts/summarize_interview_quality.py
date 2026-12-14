"""Offline arithmetic over development observations and explicitly non-blind review labels."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path


def main(root):
    def read(name): return json.loads((root/name).read_text(encoding='utf-8-sig'))
    ab=read('focus-development-ab.json')
    review=read('focus-development-review.json')
    scores=read('score-development-repeat.json')
    retrieval=read('retrieval-development-results.json')
    result={'development_only':True,'human_review_status':'one unblinded assistant review, no independent second reviewer',
        'raw_sha256':{name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in
                     ('focus-development-ab.json','focus-development-review.json','score-development-repeat.json','retrieval-development-results.json')},
        'alignment':{}, 'score_repeats':{}, 'retrieval':retrieval['baseline']}
    for variant in ('baseline','candidate'):
        calls=[c for c in ab['question_calls'] if c['variant']==variant]
        assert len(calls)==15
        matched=sum(review['labels_in_repeat_order'][variant][c['focus']][c['repeat']-1] for c in calls)
        result['alignment'][variant]=dict(n=len(calls), aligned=matched, rate=matched/len(calls),
            structure_valid=sum(c.get('structure_valid',False) for c in calls))
        repeated=[c for c in scores['score_calls'] if c['variant']==variant]
        result['score_repeats'][variant]=dict(calls=len(repeated), valid=sum('validated' in c for c in repeated),
            aligned_answer_scores=[i['score'] for c in repeated for i in c.get('validated',[]) if i['question_id']=='q-aligned'],
            mismatch_scores=[i['score'] for c in repeated for i in c.get('validated',[]) if i['question_id']=='q-mismatch'],
            mismatch_reasons=[i['reason'] for c in repeated for i in c.get('validated',[]) if i['question_id']=='q-mismatch'])
    grid=[]
    for entry in retrieval['threshold_development_grid']:
        threshold=entry['threshold']
        failed=[]
        for case in retrieval['cases']:
            chosen=[b for b in case['top5'] if b['score']>=threshold]
            def hit(group):
                return any(any(s['segment_id']==group['segment_id'] and s['start']<=group['start'] and s['end']>=group['end']
                    for s in block['sources']) for block in chosen)
            if case['gold_count'] and not all(hit(g) for g in case['gold']): failed.append(case['id'])
        grid.append(entry | {'partial_or_missed_case_ids':failed})
    result['threshold_development_grid']=grid
    usage=Counter()
    for call in ab['question_calls']+ab['score_calls']+scores['score_calls']:
        for k,v in call.get('usage',{}).items():
            if isinstance(v,int): usage[k]+=v
    result['chat_usage_provider_reported']=dict(usage)
    result['chat_calls']=len(ab['question_calls'])+len(ab['score_calls'])+len(scores['score_calls'])
    (root/'quality-development-summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=True))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    main(parser.parse_args().root)
