"""A tiny, swappable interface to Large Language Models.

The rest of the app only ever calls:

    llm = get_llm()
    reply = llm.complete(system="...", messages=[Message("user", "...")])

It never imports a vendor SDK directly. To switch from Gemini to Groq you
change `LLM_PROVIDER` in `.env`; to add OpenAI later you write one more
small class below. This is the "adapter" pattern.

`FakeLLM` returns pre-written replies. Tests use it, so they run without
an API key, without internet and without using up the free quota.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal

from magnus_pulse import config


@dataclass(frozen=True)
class Message:
    """One turn in a conversation."""

    role: Literal["user", "assistant"]
    content: str


class LLMError(Exception):
    """Any LLM problem, with a message that is safe to show to the user."""


class LLMProvider(ABC):
    """What every provider must offer: text in, text out."""

    name: str = "base"
    model: str = ""

    @abstractmethod
    def complete(self, system: str, messages: list[Message]) -> str:
        """Send a system instruction plus conversation; return the reply text."""


# ---------------------------------------------------------------------------
# Real providers. SDKs are imported inside __init__, so you only need the
# library for the provider you actually use.
# ---------------------------------------------------------------------------
class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self, api_key: str, model: str):
        from google import genai

        self.model = model
        self._client = genai.Client(api_key=api_key)

    def complete(self, system: str, messages: list[Message]) -> str:
        from google.genai import errors, types

        # Gemini calls the assistant role "model".
        contents = [
            types.Content(
                role="model" if m.role == "assistant" else "user",
                parts=[types.Part(text=m.content)],
            )
            for m in messages
        ]
        try:
            response = self._client.models.generate_content(
                model=self.model,
                contents=contents,
                config=types.GenerateContentConfig(system_instruction=system),
            )
        except errors.APIError as e:
            raise LLMError(_friendly_error(getattr(e, "code", None), str(e))) from e
        except Exception as e:  # network problems etc.
            raise LLMError(f"Could not reach Gemini: {e}") from e

        if not response.text:
            raise LLMError("Gemini returned an empty reply. Please try again.")
        return response.text


class GroqProvider(LLMProvider):
    name = "groq"

    def __init__(self, api_key: str, model: str):
        from groq import Groq

        self.model = model
        self._client = Groq(api_key=api_key, timeout=30, max_retries=2)

    def complete(self, system: str, messages: list[Message]) -> str:
        import groq

        chat = [{"role": "system", "content": system}]
        chat += [{"role": m.role, "content": m.content} for m in messages]
        try:
            response = self._client.chat.completions.create(model=self.model, messages=chat)
        except groq.APIStatusError as e:
            raise LLMError(_friendly_error(e.status_code, str(e))) from e
        except groq.GroqError as e:
            raise LLMError(f"Could not reach Groq: {e}") from e

        text = response.choices[0].message.content
        if not text:
            raise LLMError("Groq returned an empty reply. Please try again.")
        return text


class FakeLLM(LLMProvider):
    """Returns scripted replies in order. Records every call for tests to inspect."""

    name = "fake"
    model = "fake"

    def __init__(self, replies: list[str]):
        self._replies = list(replies)
        self.calls: list[tuple[str, list[Message]]] = []

    def complete(self, system: str, messages: list[Message]) -> str:
        self.calls.append((system, list(messages)))
        if not self._replies:
            raise LLMError("FakeLLM has no more scripted replies.")
        return self._replies.pop(0)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------
_PROVIDERS: dict[str, type[LLMProvider]] = {
    "gemini": GeminiProvider,
    "groq": GroqProvider,
}


def get_llm(provider: str | None = None) -> LLMProvider:
    """Build the provider named in config (or `provider`), with its key and model."""
    name = (provider or config.get_llm_provider_name()).lower()
    if name not in _PROVIDERS:
        raise LLMError(f"Unknown LLM provider '{name}'. Use one of: {', '.join(_PROVIDERS)}.")

    api_key = config.get_api_key(name)
    if not api_key:
        raise LLMError(
            f"No API key found for {name}. Add {name.upper()}_API_KEY to your .env file "
            "(running locally) or to the app's Secrets (Streamlit Community Cloud)."
        )
    return _PROVIDERS[name](api_key=api_key, model=config.get_model_name(name))


def _friendly_error(status: int | None, detail: str) -> str:
    if status == 429:
        return "The free LLM quota is used up for the moment. Please wait a minute and try again."
    if status in (401, 403):
        return "The LLM API key was rejected. Check the key in your .env file or the app's Secrets."
    if status == 404:
        return ("The LLM model was not found. Set a current model name (e.g. GEMINI_MODEL) "
                "in your .env file or the app's Secrets.")
    return f"The LLM service returned an error ({status}): {detail[:200]}"
