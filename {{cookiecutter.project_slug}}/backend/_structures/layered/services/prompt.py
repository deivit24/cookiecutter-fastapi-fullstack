from dataclasses import dataclass

from app.core import llm
from app.core.config import settings
from app.core.exceptions import PayloadTooLarge
from app.core.llm import ChatMessage

BASE_SYSTEM_PROMPT = (
    "You are a helpful assistant. Answer clearly and concisely, and use Markdown when it helps."
)


@dataclass(frozen=True)
class Prompt:
    messages: list[ChatMessage]
    prompt_tokens: int  # as counted for the budget (the provider's count may differ slightly)
    dropped: int  # older history messages that did not fit


def join_prompts(*prompts: str | None) -> str | None:
    """Workspace then conversation instructions, as one system prompt addition."""
    text = "\n\n".join(p.strip() for p in prompts if p and p.strip())
    return text or None


def input_budget(model: str) -> int:
    """Tokens the prompt may use: the context window minus room for the answer."""
    window = llm.context_window(model)
    return max(window - settings.LLM_RESPONSE_TOKENS, window // 2)


def build_prompt(
    *,
    question: str,
    history: list[ChatMessage],
    model: str,
    system_prompt: str | None = None,
) -> Prompt:
    """System prompt, as much recent history as fits (oldest first), then the question.

    `history` is oldest first. It is filled newest first, so the oldest turns are dropped.
    """
    system: ChatMessage = {
        "role": "system",
        "content": "\n\n".join(p for p in (BASE_SYSTEM_PROMPT, system_prompt) if p),
    }
    user: ChatMessage = {"role": "user", "content": question}
    budget = input_budget(model)
    used = llm.count_tokens([system, user], model=model)
    if used > budget:
        raise PayloadTooLarge("The message is too long for the model's context")
    kept: list[ChatMessage] = []
    for message in reversed(history):
        tokens = llm.count_tokens([message], model=model)
        if used + tokens > budget:
            break
        kept.append(message)
        used += tokens
    kept.reverse()
    # Some providers require the first turn after the system prompt to be the user's.
    while kept and kept[0]["role"] != "user":
        used -= llm.count_tokens([kept.pop(0)], model=model)
    return Prompt(
        messages=[system, *kept, user], prompt_tokens=used, dropped=len(history) - len(kept)
    )
