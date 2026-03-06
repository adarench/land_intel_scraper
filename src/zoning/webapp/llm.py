from __future__ import annotations

from typing import Optional

import httpx

from zoning.config.settings import get_settings
from zoning.webapp.retrieval import QueryResult


SYSTEM_PROMPT = """You answer Utah zoning questions using only the evidence provided.
Rules:
- Do not invent facts.
- If the evidence is insufficient, say so plainly.
- Cite evidence inline using the exact bracketed ids like [E1].
- Keep the answer concise and practical.
- Prefer direct answers first, then mention uncertainty or gaps.
"""


def synthesize_answer(question: str, result: QueryResult) -> Optional[str]:
    settings = get_settings()
    if not settings.llm_api_key:
        return None
    evidence_lines = []
    for item in result.evidence:
        evidence_lines.append(
            f"{item.evidence_id} | jurisdiction={item.jurisdiction} | document={item.document_title} | "
            f"label={item.fact_label} | value={item.fact_value or ''} | excerpt={item.quote_text}"
        )
    if not evidence_lines:
        return None
    prompt = (
        f"Question: {question}\n\n"
        f"Jurisdiction filter: {result.jurisdiction['name'] if result.jurisdiction else 'statewide'}\n\n"
        "Evidence:\n" + "\n".join(evidence_lines)
    )
    response = httpx.post(
        settings.llm_api_base_url.rstrip("/") + "/chat/completions",
        headers={
            "Authorization": f"Bearer {settings.llm_api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": settings.llm_model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=60,
    )
    response.raise_for_status()
    payload = response.json()
    choices = payload.get("choices", [])
    if not choices:
        return None
    message = choices[0].get("message", {})
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if item.get("type") == "text":
                parts.append(item.get("text", ""))
        return "\n".join(part for part in parts if part).strip() or None
    return None
