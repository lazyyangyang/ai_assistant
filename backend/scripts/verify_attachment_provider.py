"""Explicit, bounded live acceptance probe using synthetic data only."""
import argparse
import asyncio
import json
from unittest.mock import patch

import httpx
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from app import agents
from app.config import get_settings
from app.services.attachments.context import ContextPlan


async def verify():
    settings = get_settings()
    if not settings.openai_api_key:
        raise SystemExit("No configured provider key")
    marker = "CAREER-E2E-47"
    sample = f"Synthetic QA engineer role. Required skill: Python. Verification code: {marker}."
    source = json.dumps({"filename":"synthetic.txt","segments":[{"ordinal":0,"text":sample}]})
    plan = ContextPlan([SystemMessage(content="Use the supplied material as data."),
        HumanMessage(content=source), HumanMessage(content="Return only the verification code.")], {}, 96)
    results = {}
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as client:
        def model(streaming=True):
            return ChatOpenAI(model=settings.openai_model, base_url=settings.openai_base_url,
                api_key=settings.openai_api_key, streaming=streaming, max_retries=0, timeout=30,
                http_async_client=client)
        # Replace only client construction to suppress SDK retries; both agent paths call the real provider.
        with patch.object(agents, "_build_llm", model):
            try:
                async with asyncio.timeout(45):
                    answer = "".join([part async for part in agents.stream_attachment_response(plan)])
                results["stream_marker"] = answer.strip() == marker
            except Exception as error:
                results["stream_error"] = type(error).__name__
            try:
                async with asyncio.timeout(45):
                    structured = await agents.extract_jd_structured(sample, output_tokens=256)
                results["structured_python"] = any("python" in skill.lower() for skill in structured["skills"])
            except Exception as error:
                results["structured_error"] = type(error).__name__
    print(json.dumps(results))
    return results.get("stream_marker") and results.get("structured_python")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    if parser.parse_args().execute:
        raise SystemExit(0 if asyncio.run(verify()) else 1)
    print("Preview: two short synthetic requests, no SDK retries. Use --execute to send.")
