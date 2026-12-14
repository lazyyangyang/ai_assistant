import copy
import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from fastapi import HTTPException

from app.deps import get_current_user
from app import worker
from app.main import app
from app.models.chat import ChatSession, ChatMessage
from app.models.chat_run import ChatRun
from app.models.interview import InterviewReport
from app.models.attachment import Attachment
from app.services import interview_execution as execution, interview_reports as reports
from app.services.attachments.uploads import transaction
from test_interview_runs import scenario, request, post, execute  # noqa: F401
from test_interview_execution import Events


async def questions(client, values):
    cfg, uid, files, snap = values
    cfg.interview_reports_enabled = True
    first = await execute((await post(client, snap, request(snap))).json()['id'])
    second = await execute((await post(client, snap, request(snap, previous_question_id=first.assistant_message_id,
        content='我负责订单项目。', project='订单', project_attachment_ids=[files[0]]))).json()['id'])
    assert second.status == 'succeeded'
    return second


def score_result(data, score=8):
    return {'items': [dict(question_id=q['question_id'], answer_id=q['answer_id'], status='assessed', score=score,
        reason='回答明确说明了个人实践过程。', spans=[dict(start=max(0, len(q['answer'])-8), end=len(q['answer']), quote=q['answer'][-8:])])
        for q in data['questions']]}


@pytest.mark.parametrize('answer,quote,start', [
    ('第 2 题回答：我负责缓存接口，更新数据库后删除缓存，使用集成测试验证读到新值。',
     '我负责缓存接口，更新数据库后删除缓存，使用集成测试验证读到新值。', 8),
    ('🙂说明：A\r\n e\u0301完成。', 'A\r\n e\u0301完成。', 4),
    ('我负责接口。我负责接口。最后完成测试。', '我负责接口。我负责接口。最后完成测试。', 0),
])
def test_quote_only_resolves_exact_unicode_span_without_mutating_output(answer, quote, start):
    data = {'questions':[dict(question_id='q', answer_id='a', dimension='ownership', answer=answer)]}
    output = score_result(data)
    output['items'][0]['spans'] = [{'quote':quote}]
    original = copy.deepcopy(output)
    result = reports.validate_scores(data, output)
    assert result[0]['spans'] == [{'start':start, 'end':start + len(quote), 'quote':quote}]
    assert output == original


@pytest.mark.parametrize('answer,span', [
    ('本人负责接口。', {'quote':'团队负责补偿。'}),
    ('本人负责接口。', {'quote':'本人负责接口!'}),
    ('a  b', {'quote':'a b'}),
    ('测试测试', {'quote':'测试'}),
    ('aaa', {'quote':'aa'}),
    ('缓存接口。', {'start':0, 'end':4, 'quote':'缓存接口。'}),
    ('缓存接口。', {'start':0, 'quote':'缓存接口。'}),
])
def test_quote_resolution_rejects_fabrication_ambiguity_and_wrong_explicit_offsets(answer, span):
    data = {'questions':[dict(question_id='q', answer_id='a', dimension='ownership', answer=answer),
        dict(question_id='other', answer_id=None, dimension='ownership', answer='团队负责补偿。')]}
    output = score_result({'questions':data['questions'][:1]})
    output['items'][0]['spans'] = [span]
    with pytest.raises(HTTPException) as exc:
        reports.validate_scores(data, output)
    assert exc.value.detail['code'] == 'INTERVIEW_INVALID_REPORT'


def test_advice_only_allows_questions_with_own_evidence_and_keeps_intro_unscored():
    intro = dict(question_id='intro', answer_id='a0', turn_number=1, dimension=None,
        question='请介绍自己？', answer='我负责缓存接口。')
    question = dict(question_id='q1', answer_id='a1', turn_number=2, dimension='ownership',
        question='你负责什么？', answer='我负责缓存接口。')
    data = dict(questions=[intro, question], resume={'content':'背景'}, jd=None,
        evidence=[dict(question_id='q1', evidence_id='e1', text='团队负责补偿')])
    scores, advice = reports.messages(data)
    assert json.loads(scores[1]['content'])['questions'] == [question]
    assert json.loads(advice[1]['content'])['allowed_question_ids'] == ['q1']
    payload = {'input':data, 'scores':reports.validate_scores(data, score_result({'questions':[question]})),
               'profile':{'model':'fake'}}
    with pytest.raises(HTTPException) as exc:
        reports.assemble(payload, {'suggestions':[{'question_id':'intro', 'evidence_ids':[], 'advice':'补充介绍'}]})
    assert exc.value.detail['code'] == 'INTERVIEW_INVALID_REPORT'
    result = reports.assemble(payload, {'suggestions':[{'question_id':'q1', 'evidence_ids':['e1'], 'advice':'核对团队边界'}]})
    assert result['items'][0]['score'] is None and result['items'][0]['answer'] == intro['answer']
    assert result['coverage'] == dict(questions=2, answered=2, assessed=1, dimensions=1)


async def good_model(messages, settings):
    data = json.loads(messages[1]['content'])
    if data['stage'] == 'score':
        return score_result(data)
    e = data['evidence'][0]
    return {'suggestions': [dict(question_id=e['question_id'], evidence_ids=[e['evidence_id']], advice='建议核对资料描述与本次回答的区别。')]}


async def report_state(client, snap):
    return await client.get(f"/api/interviews/{snap['session_id']}/report")


@pytest.mark.asyncio
@pytest.mark.parametrize('quote_only', [False, True])
async def test_report_final_answer_scoring_isolation_and_atomic_completion(async_client, scenario, monkeypatch, quote_only):
    cfg, uid, files, snap = scenario
    question = await questions(async_client, scenario)
    calls = []
    async def model(messages, settings):
        calls.append(messages)
        result = await good_model(messages, settings)
        if quote_only and 'items' in result:
            for item in result['items']:
                item['spans'] = [{'quote': span['quote']} for span in item['spans']]
        return result
    monkeypatch.setattr(execution, 'generate', model)
    answer = '我独立实现补偿队列。' + 'x'*3000 + 'TAIL_END'
    body = request(snap, action='report', previous_question_id=question.assistant_message_id, content=answer)
    accepted = await post(async_client, snap, body)
    assert accepted.status_code == 200
    run = await execute(accepted.json()['id'])
    assert run.status == 'succeeded'
    assert [json.loads(c[1]['content'])['stage'] for c in calls] == ['score', 'advice']
    assert 'TAIL_END' in calls[0][1]['content'] and 'TAIL_MARKER' not in calls[0][1]['content']
    assert 'TAIL_MARKER' in calls[1][1]['content']
    result = (await report_state(async_client, snap)).json()['result']
    assert result['overall_score'] == 8 and result['coverage']['assessed'] == 1
    assert result['items'][1]['answer'] == answer and result['items'][1]['spans'][0]['quote'] == 'TAIL_END'
    assert result['items'][0]['score'] is None and result['dimensions'][1]['score'] is None
    async with transaction(write=False) as db:
        session = await db.get(ChatSession, snap['session_id'])
        assert session.status.value == 'completed' and session.feedback is None
        assert (await db.get(ChatMessage, run.assistant_message_id)).content == run.result_text
    assert (await post(async_client, snap, body)).json()['id'] == run.id
    assert len(calls) == 2
    cfg.interview_reports_enabled = cfg.interview_runs_enabled = False
    assert (await report_state(async_client, snap)).json()['result'] == result
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id='other')
    assert (await report_state(async_client, snap)).status_code == 404
    app.dependency_overrides.pop(get_current_user)
    assert (await report_state(async_client, snap)).status_code == 401
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=uid)
    assert (await async_client.delete(f"/api/chat/sessions/{snap['session_id']}")).status_code == 204
    async with transaction(write=False) as db:
        assert await db.scalar(select(InterviewReport.id).where(InterviewReport.run_id == run.id)) is None
        assert await db.get(Attachment, files[0]) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize('with_question', [False, True])
async def test_no_answer_is_null_not_zero_without_model_call(async_client, scenario, monkeypatch, with_question):
    cfg, _, _, snap = scenario
    cfg.interview_reports_enabled = True
    qid = None
    if with_question:
        qid = (await execute((await post(async_client, snap, request(snap))).json()['id'])).assistant_message_id
    async def forbidden(*args):
        pytest.fail('unassessed report should not call model')
    monkeypatch.setattr(execution, 'generate', forbidden)
    run = await execute((await post(async_client, snap, request(snap, action='report', previous_question_id=qid))).json()['id'])
    assert run.status == 'succeeded'
    result = (await report_state(async_client, snap)).json()['result']
    assert result['overall_score'] is None and result['coverage']['assessed'] == 0
    assert all(d['score'] is None for d in result['dimensions'])
    assert len(result['items']) == int(with_question)


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['answer_id', 'quote', 'question_id', 'score_in_advice', 'advice_reference', 'json', 'provider'])
async def test_invalid_reports_fail_without_ending_session_and_retry_reuses_answers(async_client, scenario, monkeypatch, fault):
    cfg, uid, files, snap = scenario
    q = await questions(async_client, scenario)
    async def broken(messages, settings):
        data = json.loads(messages[1]['content'])
        if fault == 'provider':
            raise RuntimeError('private upstream body')
        if fault == 'json':
            raise HTTPException(422, {'code':'INTERVIEW_INVALID_QUESTION', 'message':'invalid json'})
        result = await good_model(messages, settings)
        if data['stage'] == 'score':
            if fault == 'answer_id': result['items'][0]['answer_id'] = 'fabricated'
            if fault == 'question_id': result['items'][0]['question_id'] = 'fabricated'
            if fault == 'quote': result['items'][0]['spans'][0]['quote'] = '资料内容不能冒充回答'
        elif fault == 'score_in_advice': result['overall_score'] = 10
        elif fault == 'advice_reference': result['suggestions'][0]['evidence_ids'] = ['invented']
        return result
    monkeypatch.setattr(execution, 'generate', broken)
    body = request(snap, action='report', previous_question_id=q.assistant_message_id, content='我独立完成补偿机制并进行了失败验证。')
    failed = await execute((await post(async_client, snap, body)).json()['id'])
    assert failed.status == 'failed'
    response = (await report_state(async_client, snap)).json()
    assert response['result'] is None
    async with transaction(write=False) as db:
        assert (await db.get(ChatSession, snap['session_id'])).status.value == 'active'
        row = await db.scalar(select(InterviewReport).where(InterviewReport.run_id == failed.id))
        assert row.status == 'failed' and 'private upstream body' not in json.dumps(row.payload)
    assert (await post(async_client, snap, request(snap, previous_question_id=q.assistant_message_id, content='continue'))).status_code == 409
    # Background history remains reportable after a file's current parse version changes.
    async with transaction() as db:
        (await db.get(Attachment, files[0])).result_version = 2
    monkeypatch.setattr(execution, 'generate', good_model)
    retry = await post(async_client, snap, request(snap, action='report', retry_of_run_id=failed.id))
    assert retry.status_code == 200
    completed = await execute(retry.json()['id'])
    assert completed.status == 'succeeded' and completed.user_message_id == failed.user_message_id
    assert files[0] in (await report_state(async_client, snap)).json()['invalid_material_ids']


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['score', 'advice'])
async def test_cancel_late_report_does_not_commit_session(async_client, scenario, monkeypatch, stage):
    _, _, _, snap = scenario
    q = await questions(async_client, scenario)
    rid = (await post(async_client, snap, request(snap, action='report', previous_question_id=q.assistant_message_id,
        content='我负责实现与验证。'))).json()['id']
    async def cancel(messages, settings):
        if json.loads(messages[1]['content'])['stage'] == stage:
            async with transaction() as db:
                (await db.get(ChatRun, rid)).cancel_requested = True
        return await good_model(messages, settings)
    monkeypatch.setattr(execution, 'generate', cancel)
    result = await execute(rid)
    assert result.status == 'cancelled'
    async with transaction(write=False) as db:
        assert (await db.get(ChatSession, snap['session_id'])).status.value == 'active'
        row = await db.scalar(select(InterviewReport).where(InterviewReport.run_id == rid))
        assert row.status == 'cancelled' and 'result' not in row.payload


@pytest.mark.asyncio
async def test_over_budget_report_never_truncates_or_calls_model(async_client, scenario, monkeypatch):
    _, _, _, snap = scenario
    q = await questions(async_client, scenario)
    async def forbidden(*args):
        pytest.fail('over-budget input reached model')
    monkeypatch.setattr(execution, 'generate', forbidden)
    answer = '中文'*12000 + 'TAIL'
    rid = (await post(async_client, snap, request(snap, action='report', previous_question_id=q.assistant_message_id, content=answer))).json()['id']
    run = await execute(rid)
    assert run.status == 'failed' and run.error_code == 'INTERVIEW_BUDGET_EXCEEDED'
    async with transaction(write=False) as db:
        row = await db.scalar(select(InterviewReport).where(InterviewReport.run_id == rid))
        assert row.payload['input']['questions'][-1]['answer'] == answer


@pytest.mark.asyncio
async def test_answer_before_failed_next_question_is_still_evaluated(async_client, scenario, monkeypatch):
    _, _, files, snap = scenario
    q = await questions(async_client, scenario)
    async def broken(*args):
        raise RuntimeError('question generation failed')
    monkeypatch.setattr(execution, 'generate', broken)
    failed = await execute((await post(async_client, snap, request(snap, previous_question_id=q.assistant_message_id,
        content='这是已经提交的真实回答。', project='订单', project_attachment_ids=[files[0]]))).json()['id'])
    assert failed.status == 'failed'
    monkeypatch.setattr(execution, 'generate', good_model)
    report = await execute((await post(async_client, snap, request(snap, action='report', previous_question_id=q.assistant_message_id))).json()['id'])
    assert report.status == 'succeeded'
    result = (await report_state(async_client, snap)).json()['result']
    assert len(result['items']) == 2 and result['items'][-1]['answer_id'] == failed.user_message_id


def test_material_changes_cannot_change_scoring_input_or_aggregate():
    data = dict(questions=[dict(question_id='q', answer_id='a', question='如何处理？', answer='我实现并验证了流程。',
        dimension='ownership', turn_number=1)], evidence=[], resume={'content':'short'}, jd=None)
    richer = copy.deepcopy(data)
    richer.update(resume={'content':'更多简历成果'}, evidence=[{'question_id':'q', 'evidence_id':'e', 'text':'团队新增补偿任务'}], jd={'skills':['other']})
    assert reports.messages(data)[0] == reports.messages(richer)[0]
    scores = reports.validate_scores(data, score_result({'questions':data['questions']}, score=0))
    result = reports.assemble({'input':data, 'scores':scores, 'profile':{'model':'fake'}}, {'suggestions':[]})
    assert result['overall_score'] == 0 and result['coverage']['dimensions'] == 1
    insufficient = score_result({'questions':data['questions']})
    insufficient['items'][0].update(status='insufficient', score=None)
    result = reports.assemble({'input':data, 'scores':reports.validate_scores(data, insufficient), 'profile':{'model':'fake'}}, {'suggestions':[]})
    assert result['overall_score'] is None


def test_report_migration_preserves_history(tmp_path, monkeypatch):
    import sqlite3
    from alembic import command
    from alembic.config import Config
    path = tmp_path/'reports.db'
    monkeypatch.setenv('DATABASE_URL', f'sqlite+aiosqlite:///{path.as_posix()}')
    cfg = Config('alembic.ini')
    command.upgrade(cfg, 'a018_interview_turns')
    command.upgrade(cfg, 'head')
    command.downgrade(cfg, 'a018_interview_turns')
    command.upgrade(cfg, 'head')
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO interview_reports(id,snapshot_id,run_id,attempt,status,payload) VALUES ('r','s','run',1,'prepared','{}')")
    with pytest.raises(RuntimeError, match='Refusing'):
        command.downgrade(cfg, 'a018_interview_turns')


@pytest.mark.asyncio
async def test_report_gate_idempotency_and_bounded_retry(async_client, scenario, monkeypatch):
    cfg, _, _, snap = scenario
    q = await questions(async_client, scenario)
    cfg.interview_reports_enabled = False
    body = request(snap, action='report', previous_question_id=q.assistant_message_id, content='我设计并验证补偿队列')
    assert (await post(async_client, snap, body)).status_code == 503
    cfg.interview_reports_enabled = True
    responses = await asyncio.gather(post(async_client, snap, body), post(async_client, snap, body))
    assert all(r.status_code == 200 for r in responses)
    assert responses[0].json()['id'] == responses[1].json()['id']
    assert (await post(async_client, snap, body | {'content':'changed'})).status_code == 409
    async def broken(*args):
        raise TimeoutError()
    monkeypatch.setattr(execution, 'generate', broken)
    run = await execute(responses[0].json()['id'])
    original_answer = run.user_message_id
    for _ in range(cfg.interview_retrieval.max_attempts - 1):
        retry = await post(async_client, snap, request(snap, action='report', retry_of_run_id=run.id))
        assert retry.status_code == 200
        run = await execute(retry.json()['id'])
        assert run.status == 'failed' and run.user_message_id == original_answer
    rejected = await post(async_client, snap, request(snap, action='report', retry_of_run_id=run.id))
    assert rejected.status_code == 409 and rejected.json()['detail']['code'] == 'INTERVIEW_RETRY_LIMIT'
    state = (await async_client.get(f"/api/interviews/{snap['session_id']}/execution")).json()
    assert state['action'] == 'report' and not state['can_retry'] and not state['can_fallback']


@pytest.mark.asyncio
async def test_unanswered_grounded_question_has_no_score_but_can_offer_background(async_client, scenario, monkeypatch):
    _, _, _, snap = scenario
    q = await questions(async_client, scenario)
    calls = []
    async def model(messages, settings):
        calls.append(json.loads(messages[1]['content'])['stage'])
        return await good_model(messages, settings)
    monkeypatch.setattr(execution, 'generate', model)
    run = await execute((await post(async_client, snap, request(snap, action='report', previous_question_id=q.assistant_message_id))).json()['id'])
    result = (await report_state(async_client, snap)).json()['result']
    assert run.status == 'succeeded' and calls == ['advice']
    assert result['overall_score'] is None and result['items'][-1]['status'] == 'unanswered'
    assert result['items'][-1]['answer_id'] is None and result['suggestions']


@pytest.mark.asyncio
async def test_expired_report_lease_cannot_publish_or_replay_model(async_client, scenario, monkeypatch):
    cfg, _, _, snap = scenario
    q = await questions(async_client, scenario)
    rid = (await post(async_client, snap, request(snap, action='report', previous_question_id=q.assistant_message_id, content='我设计补偿队列'))).json()['id']
    calls = []
    async def lost_lease(messages, settings):
        calls.append(messages)
        async with transaction() as db:
            (await db.get(ChatRun, rid)).lease_until = 1
        return await good_model(messages, settings)
    monkeypatch.setattr(execution, 'generate', lost_lease)
    old_run = await execute(rid)
    assert old_run.status == 'running'
    await worker.claim('replacement')
    await worker.execute(old_run, Events())
    async with transaction(write=False) as db:
        run = await db.get(ChatRun, rid)
        row = await db.scalar(select(InterviewReport).where(InterviewReport.run_id == rid))
        session = await db.get(ChatSession, snap['session_id'])
        assert run.status == row.status == 'interrupted' and session.status.value == 'active'
        assert not (await db.get(ChatMessage, run.assistant_message_id)).content
    assert len(calls) == 1 and (await report_state(async_client, snap)).json()['result'] is None
