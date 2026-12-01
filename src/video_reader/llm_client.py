# Adapted from AI-Video-Transcriber backend/llm_client.py, Apache-2.0.
# Changes: Responses API; no automatic retries; reject incomplete/refused/empty output.
from __future__ import annotations
import asyncio
from .errors import PipelineError

async def complete_response(client, **kwargs):
    response = await asyncio.to_thread(client.responses.create, **kwargs)
    if response.status != "completed":
        detail = getattr(response, "incomplete_details", None)
        raise PipelineError("llm_incomplete", "模型未完整完成總結，不會將部分輸出當作成功",
                            reason=getattr(detail, "reason", None), response_id=response.id)
    text = response.output_text.strip()
    if not text:
        raise PipelineError("llm_empty", "模型未返回有效總結正文，可能拒答或輸出為空",
                            response_id=response.id)
    return text, response

