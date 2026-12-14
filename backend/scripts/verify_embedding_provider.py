"""Bounded live embedding and generation smoke check; synthetic data, no database writes."""
import argparse
import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from app.config import get_settings
from app.services import interview_index as indexes
from app.services import interview_retrieval as retrieval
from app.services import interview_execution as execution


DOCUMENTS = [
    '订单缓存项目：我负责 Redis 缓存读取接口。数据库提交后删除缓存，删除失败由团队的补偿任务重试。',
    '简历解析项目：我负责用 pdfplumber 提取 PDF 文字，保留页码；扫描件缺少文字层时提示需要 OCR。',
    '登录安全项目：刷新令牌保存在 HttpOnly Cookie，Access Token 只保存在标签页内存，不跨标签页同步身份。',
    '语音项目：浏览器录音后由 FFmpeg 把 WebM 转为 WAV，再调用语音识别服务得到文本。',
    '搜索项目：使用倒排索引和中文分词支持商品关键词搜索，并对热词结果建立缓存。',
    '图片项目：上传后检查图片像素和文件大小，生成缩略图供列表展示。',
    '定时任务项目：每天凌晨生成销售统计日报，并通过任务表记录失败和重试次数。',
    '支付项目：使用订单号作为幂等键，避免重复回调导致同一订单重复扣款。',
    '物流项目：通过运单号查询包裹位置，保存物流节点和签收时间。',
    '监控项目：记录接口延迟和错误率，连续超过阈值时发送告警。',
]
QUERIES = [
    ('数据库更新后，缓存删除失败怎么处理？', 0),
    ('怎样提取 PDF 文字并处理扫描件？', 1),
    ('如何避免多个浏览器标签页共享登录身份？', 2),
    ('录音格式如何转换后进行转文字？', 3),
]


def safe_failure(exc):
    value = {'error_type': type(exc).__name__}
    status = getattr(exc, 'status_code', None)
    if isinstance(status, int):
        value['http_status'] = status
    detail = getattr(exc, 'detail', None)
    if isinstance(detail, dict):
        value['failure_code'] = detail.get('code')
        if type(exc).__name__ == 'HTTPException':
            value['failure_message'] = detail.get('message')
    # Never persist raw provider errors, headers, credential-bearing settings or tracebacks.
    return value


async def verify(output, execute, embedding_model=None, dimensions=None):
    result = {'timestamp': datetime.now(timezone.utc).isoformat(), 'synthetic_only': True,
              'database_writes': False, 'steps': [], 'automatic_pass': False}
    try:
        settings = get_settings()
    except Exception as exc:
        result.update(safe_failure(exc), stage='configuration_load')
    else:
        cfg = settings.interview_retrieval
        result['configuration'] = dict(embedding_model=cfg.embedding_model,
            dimensions=cfg.embedding_dimensions, batch_size=cfg.embedding_batch_size,
            embedding_ready=settings.embedding_provider_ready,
            independent_embedding=bool(settings.embedding_base_url.strip() and settings.embedding_api_key.strip()),
            chat_key_present=bool(settings.openai_api_key), chat_model=settings.openai_model,
            interview_model=cfg.model, interview_context_tokens=cfg.context_tokens)
        if embedding_model is not None or dimensions is not None:
            cfg = cfg.model_validate(cfg.model_dump() | {
                'embedding_model': embedding_model or cfg.embedding_model,
                'embedding_dimensions': dimensions if dimensions is not None else cfg.embedding_dimensions})
            settings.interview_retrieval = cfg
            result['embedding_probe_override'] = dict(model=cfg.embedding_model, dimensions=cfg.embedding_dimensions,
                note='explicit CLI override only; local .env unchanged')
        if not execute:
            print(json.dumps(result['configuration'], ensure_ascii=False))
            return True
        try:
            if not settings.embedding_provider_ready or not cfg.embedding_model or cfg.embedding_dimensions <= 0:
                raise ValueError('Missing embedding configuration')
            if cfg.embedding_batch_size > 10:
                raise ValueError('This Bailian probe requires batches no larger than ten')

            async def embed(stage, texts):
                started = time.monotonic()
                step = {'stage': stage, 'input_count': len(texts)}
                result['steps'].append(step)
                vectors = await indexes.embed(texts, settings)
                indexes.validate_vectors(vectors, len(texts), cfg.embedding_dimensions)
                step.update(seconds=round(time.monotonic()-started, 3), count=len(vectors),
                    dimensions=sorted({len(v) for v in vectors}), finite_nonzero=True)
                return vectors

            vectors = []
            for start in range(0, len(DOCUMENTS), cfg.embedding_batch_size):
                vectors.extend(await embed('documents', DOCUMENTS[start:start+cfg.embedding_batch_size]))
            queries = await embed('queries', [q for q, _ in QUERIES])
            result['retrieval'] = []
            for (query, expected), vector in zip(QUERIES, queries):
                ranking = sorted(enumerate(vectors), key=lambda item: retrieval.cosine(vector, item[1]), reverse=True)
                result['retrieval'].append(dict(query=query, expected=expected, top1=ranking[0][0],
                    passed=ranking[0][0] == expected,
                    top3=[{'document':i, 'cosine':round(retrieval.cosine(vector, v),6)} for i,v in ranking[:3]]))
            result['embedding_pass'] = True
            result['retrieval_pass'] = all(r['passed'] for r in result['retrieval'])
            # Explicit probe-only profile: this is a small request budget, NOT a verified model capacity.
            local = settings.model_copy(deep=True)
            local.interview_retrieval.model = cfg.model or settings.openai_model
            local.interview_retrieval.context_tokens = 12000
            result['probe_profile'] = dict(model=local.interview_retrieval.model,
                context_tokens=12000, output_tokens=cfg.output_tokens,
                note='probe-only request budget; local .env unchanged, not model capacity verification')
            snapshot = {'resume':{'content':'合成候选人：负责订单项目的缓存读取接口。'}, 'jd_context':None}
            for grounded in (True, False):
                step = {'stage':'grounded_question' if grounded else 'no_evidence_question'}
                result['steps'].append(step)
                started = time.monotonic()
                evidence = [dict(attachment_id='synthetic-orders', ordinal=0,
                    text=DOCUMENTS[result['retrieval'][0]['top1']], filename='synthetic.md')] if grounded else []
                reason = 'retrieved' if grounded else 'no_evidence'
                included, _, messages, budget = retrieval.budget(snapshot,
                    {'project':'订单缓存', 'focus':'缓存失效失败处理', 'question':None, 'answer':None}, [], evidence, reason, local)
                value = await execution.generate(messages, local)
                step['raw_output'] = value
                for item in included:
                    item['state'] = 'submitted'
                validated = retrieval.validate_result({'evidence':included, 'retrieval_state':reason}, value)
                step.update(seconds=round(time.monotonic()-started, 3), output=validated, budget=budget,
                    evidence=included, valid=True)
            result['automatic_pass'] = result['retrieval_pass']
        except Exception as exc:
            result.update(safe_failure(exc))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k not in ('retrieval', 'steps')}, ensure_ascii=True))
    return result['automatic_pass']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--embedding-model')
    parser.add_argument('--dimensions', type=int)
    args = parser.parse_args()
    raise SystemExit(0 if asyncio.run(verify(args.output, args.execute, args.embedding_model, args.dimensions)) else 1)
