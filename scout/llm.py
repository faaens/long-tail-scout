"""Optional analyst brief through any OpenAI-compatible chat API (Mistral, OpenRouter, Ollama, OpenAI...).

Without LLM_BASE_URL the agent writes a plain template brief. The model may downgrade WATCH to SKIP,
never upgrade: hard risk flags stay in force whatever it says.
"""
from __future__ import annotations

import json
import os
import urllib.request

SYSTEM = (
    "You are a cautious onchain analyst. You get evidence about a new Solana token pool from CoinGecko's onchain API (pool, token info, recent trades) "
    "and the Solana mint account. In the brief, use no verdict word other than your own verdict. Reply with JSON only: {\"verdict\": \"WATCH\"|\"SKIP\"|\"AVOID\", \"brief\": \"<=60 words\"}. "
    "Cite only numbers present in the evidence. This is research, not financial advice."
)


def configured() -> bool:
    return bool(os.environ.get("LLM_BASE_URL") and os.environ.get("LLM_MODEL"))


def template_brief(symbol: str, decision: dict) -> str:
    parts = [f"{symbol}: {decision['verdict']}."]
    if decision["flags"]:
        parts.append("Risks: " + "; ".join(decision["flags"]) + ".")
    if decision["momentum"]:
        parts.append("Activity: " + "; ".join(decision["momentum"]) + ".")
    if decision["quality"]:
        parts.append("Quality: " + "; ".join(decision["quality"]) + ".")
    return " ".join(parts)


def ask(evidence: dict, rule_verdict: str) -> dict | None:
    base = os.environ["LLM_BASE_URL"].rstrip("/")
    body = {
        "model": os.environ["LLM_MODEL"],
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Rule engine verdict: {rule_verdict}\nEvidence:\n{json.dumps(evidence, default=str)}"},
        ],
    }
    headers = {"Content-Type": "application/json"}
    if os.environ.get("LLM_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['LLM_API_KEY']}"
    req = urllib.request.Request(f"{base}/chat/completions", data=json.dumps(body).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            text = json.loads(resp.read())["choices"][0]["message"]["content"]
        start, end = text.find("{"), text.rfind("}")
        return json.loads(text[start : end + 1])
    except Exception:
        return None


def valid(answer: dict, rule_verdict: str) -> bool:
    """Reject answers whose verdict is unknown or whose brief argues for a different verdict."""
    verdict = answer.get("verdict")
    brief = str(answer.get("brief") or "")
    if verdict not in ("WATCH", "SKIP", "AVOID") or not brief.strip():
        return False
    final = merge(rule_verdict, verdict)
    return not any(word in brief.upper() for word in {"WATCH", "SKIP", "AVOID"} - {final})


def merge(rule_verdict: str, llm_verdict: str | None) -> str:
    """The model can only make a verdict more cautious."""
    if rule_verdict == "WATCH" and llm_verdict == "SKIP":
        return "SKIP"
    return rule_verdict
