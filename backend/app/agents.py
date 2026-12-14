"""LangChain-based agent streaming service."""

from collections.abc import AsyncGenerator
import json

from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from openai import BadRequestError

from app.config import get_settings
from app.prompts import AGENT_SYSTEM_PROMPTS, INTERVIEW_EVALUATOR_SYSTEM
from app.services.attachments.context import ContextPlan
from app.services.attachments.uploads import UploadError


def _build_llm(streaming: bool = True) -> ChatOpenAI:
    settings = get_settings()
    return ChatOpenAI(
        model=settings.openai_model,
        api_key=settings.openai_api_key,
        base_url=settings.openai_base_url,
        streaming=streaming,
    )


async def stream_agent_response(
    agent_type: str,
    history: list[dict[str, str]],
    resume_context: str | None = None,
    jd_context: dict[str, object] | None = None,
) -> AsyncGenerator[str, None]:
    """Stream LLM response token-by-token.

    Args:
        agent_type: One of "jd", "resume", "interview".
        history: List of {"role": "user"|"assistant", "content": "..."}.

    Yields:
        Individual text tokens as they arrive.
    """
    system_prompt = AGENT_SYSTEM_PROMPTS.get(agent_type)
    if not system_prompt:
        yield f"未知的 Agent 类型: {agent_type}"
        return

    messages = build_agent_messages(agent_type, history, resume_context, jd_context)
    async for token in _stream_messages(_build_llm(streaming=True), messages):
        yield token


def build_agent_messages(agent_type, history, resume_context=None, jd_context=None) -> list[BaseMessage]:
    messages = [SystemMessage(content=AGENT_SYSTEM_PROMPTS[agent_type])]
    if resume_context:
        messages.append(
            SystemMessage(
                content=(
                    "补充上下文（用户当前选中的简历内容）：\n"
                    f"{resume_context[:8000]}"
                )
            )
        )
    if jd_context:
        messages.append(
            SystemMessage(
                content=(
                    "补充上下文（用户此前保存的 JD 结构化结果）：\n"
                    f"{json.dumps(jd_context, ensure_ascii=False)}"
                )
            )
        )
    for msg in history:
        if msg["role"] == "user":
            messages.append(HumanMessage(content=msg["content"]))
        else:
            messages.append(AIMessage(content=msg["content"]))
    return messages

async def stream_attachment_response(plan: ContextPlan) -> AsyncGenerator[str, None]:
    llm = _build_llm(streaming=True).bind(max_tokens=plan.output_tokens)
    try:
        async for token in _stream_messages(llm, plan.messages):
            yield token
    except BadRequestError as exc:
        if exc.code in {"context_length_exceeded", "context_window_exceeded"}:
            raise UploadError(422, "CONTEXT_BUDGET_EXCEEDED", "模型拒绝超长上下文，请缩小内容") from exc
        raise


async def _stream_messages(llm, messages):

    async for chunk in llm.astream(messages):
        if isinstance(chunk, AIMessageChunk) and isinstance(chunk.content, str):
            yield chunk.content


def jd_extraction_messages(jd_text):
    return [
        SystemMessage(content=(
            "你是 JD 结构化抽取器。请把输入 JD 解析为 JSON，且仅输出 JSON。"
            '字段固定为: "skills", "responsibilities", "hard_requirements", "summary"。'
            "skills/responsibilities/hard_requirements 必须是字符串数组，summary 为字符串。"
        )),
        HumanMessage(content=jd_text),
    ]


async def extract_jd_structured(jd_text: str, *, output_tokens=None) -> dict[str, object]:
    """提取并校验 JD；错误交给 Worker 记录，避免空结果覆盖已有分析。"""
    llm = _build_llm(streaming=False)
    if output_tokens is not None:
        llm = llm.bind(max_tokens=output_tokens)
    response = await llm.ainvoke(jd_extraction_messages(jd_text))
    content = response.content if isinstance(response.content, str) else str(response.content)
    result = json.loads(content)
    if not isinstance(result, dict) or not isinstance(result.get('summary'), str):
        raise ValueError('Invalid JD summary')
    list_fields = ('skills', 'responsibilities', 'hard_requirements')
    for field in list_fields:
        if not isinstance(result.get(field), list) or not all(isinstance(item, str) for item in result[field]):
            raise ValueError('Invalid JD list')
    if not result['summary'].strip() and not any(result[field] for field in list_fields):
        raise ValueError('Empty JD extraction')
    return {field: result[field] for field in (*list_fields, 'summary')}


async def extract_interview_feedback(
    *,
    history: list[dict[str, str]],
    resume_context: str | None = None,
    jd_context: dict[str, object] | None = None,
) -> dict[str, object]:
    """Extract interview evaluation JSON from conversation history."""

    def build_transcript(items: list[dict[str, str]]) -> str:
        lines: list[str] = []
        for msg in items:
            role = msg.get("role", "")
            content = msg.get("content", "")
            role_label = "面试官" if role == "assistant" else "候选人"
            lines.append(f"[{role_label}] {content[:2000]}")
        return "\n".join(lines)[:12000]

    llm = _build_llm(streaming=False)
    messages: list[SystemMessage | HumanMessage] = [
        SystemMessage(content=INTERVIEW_EVALUATOR_SYSTEM),
        HumanMessage(content=build_transcript(history)),
    ]

    if resume_context:
        messages.insert(
            1,
            SystemMessage(
                content=(
                    "候选人简历摘要（可用于打分与改进建议）：\n"
                    f"{resume_context[:8000]}"
                )
            ),
        )
    if jd_context:
        messages.insert(
            1,
            SystemMessage(
                content=(
                    "目标 JD 结构化结果（可用于打分与改进建议）：\n"
                    f"{json.dumps(jd_context, ensure_ascii=False)}"
                )
            ),
        )

    fallback: dict[str, object] = {
        "overallScore": 0,
        "overallSummary": "无法生成评价（解析失败）",
        "aspects": [],
        "improvements": [],
    }

    try:
        resp = await llm.ainvoke(messages)
        content = resp.content if isinstance(resp.content, str) else str(resp.content)
        parsed = json.loads(content.strip())

        # Minimal normalization to keep frontend stable.
        overall = parsed if isinstance(parsed, dict) else {}
        improvements = overall.get("improvements", [])
        if not isinstance(improvements, list):
            overall["improvements"] = []

        aspects = overall.get("aspects", [])
        if not isinstance(aspects, list):
            overall["aspects"] = []

        overall.setdefault("overallScore", 0)
        overall.setdefault("overallSummary", "")
        return overall
    except Exception:
        return fallback
