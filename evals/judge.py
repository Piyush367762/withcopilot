"""LLM-as-judge. Active only when LLM_BACKEND=gemini; otherwise skipped (deterministic checks still gate CI)."""
import json
import os


async def judge(task: str, evidence: list, answer: str) -> float | None:
    if os.getenv("LLM_BACKEND") != "gemini":
        return None
    from agents.llm import GeminiLLM
    llm = GeminiLLM(os.getenv("JUDGE_MODEL", "gemini-2.5-pro"))
    out = await llm._json(
        "Score the ANSWER from 1-5 for groundedness in EVIDENCE and helpfulness for TASK. "
        "Penalize any claim not supported by the evidence. Return JSON {\"score\": int, \"reason\": str}.\n"
        f"TASK: {task}\nEVIDENCE: {json.dumps(evidence)[:5000]}\nANSWER: {answer}")
    return float(out["score"])
