"""Bounded live report probe. Synthetic input only; never prints credentials."""
import argparse
import asyncio
import json
import time
from pathlib import Path

from openai import AsyncOpenAI
from app.config import get_settings
from app.services import interview_reports as reports


async def verify(output, replay_input=None, output_tokens=2048):
    settings = get_settings()
    if not settings.openai_api_key:
        raise SystemExit('Provider key is not configured')
    model = settings.interview_retrieval.model or settings.openai_model
    data = dict(questions=[dict(question_id='synthetic-q1', answer_id='synthetic-a1', turn_number=1,
        dimension='ownership', question='在订单缓存项目中，你个人负责什么，如何验证？',
        answer='我负责缓存读取和更新接口。数据库更新后删除缓存；删除失败由团队补偿任务重试，我没有负责补偿任务。我使用集成测试验证更新后能读到新值。')],
        resume={'content':'合成简历：候选人负责缓存接口，团队负责补偿。'}, jd=None,
        evidence=[dict(evidence_id='synthetic-e1', question_id='synthetic-q1', filename='synthetic.md',
            text='订单项目团队实现补偿任务。测试吞吐为 3000，候选人个人负责缓存接口。')])
    if replay_input:
        replay_input = replay_input.resolve()
        if not replay_input.is_relative_to(Path(__file__).resolve().parents[2]/'frontend'/'test-results'):
            raise SystemExit('Replay only accepts isolated synthetic E2E artifacts')
        artifact = json.loads(replay_input.read_text(encoding='utf-8'))
        data = json.loads(artifact['interview_reports'][0]['payload'])['input']
    result = {'model': model, 'synthetic_only': True, 'calls': [], 'automatic_pass': False,
              'output_tokens':output_tokens, 'question_count':len(data['questions']),
              'semantic_review': 'pending; exact quote validation is not semantic acceptance'}
    async with AsyncOpenAI(api_key=settings.openai_api_key, base_url=settings.openai_base_url,
                           max_retries=0, timeout=90) as client:
        async def call(stage, messages):
            started = time.monotonic()
            entry = {'stage': stage}
            result['calls'].append(entry)
            try:
                response = await client.chat.completions.create(model=model, messages=messages,
                    max_tokens=output_tokens, response_format={'type':'json_object'}, stream=False)
                entry.update(seconds=round(time.monotonic()-started, 3),
                    usage=response.usage.model_dump() if response.usage else None,
                    finish_reason=response.choices[0].finish_reason)
                if response.choices[0].finish_reason != 'stop':
                    raise ValueError('incomplete output')
                value = json.loads(response.choices[0].message.content)
                entry['output'] = value
                return value
            except Exception as exc:
                entry.update(error_type=type(exc).__name__, seconds=round(time.monotonic()-started, 3))
                raise
        try:
            score_messages, advice_messages = reports.messages(data)
            scores = reports.validate_scores(data, await call('score', score_messages))
            result['report'] = reports.assemble({'input':data, 'scores':scores, 'profile':{'model':model}},
                                               await call('advice', advice_messages))
            result['automatic_pass'] = True
        except Exception as exc:
            result['failure_type'] = type(exc).__name__
            if isinstance(getattr(exc, 'detail', None), dict):
                result['failure_code'] = exc.detail.get('code')
                result['failure_message'] = exc.detail.get('message')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k not in ('calls','report')}, ensure_ascii=False))
    return result['automatic_pass']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--replay-input', type=Path)
    parser.add_argument('--output-tokens', type=int, choices=(2048,4096,8192,16384), default=2048)
    args = parser.parse_args()
    if args.execute:
        raise SystemExit(0 if asyncio.run(verify(args.output, args.replay_input, args.output_tokens)) else 1)
    print(f'Preview: at most two real chat requests, {args.output_tokens} output tokens each, synthetic data, no SDK retries.')
