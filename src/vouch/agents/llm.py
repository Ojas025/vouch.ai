"""Provide the llm module."""

import asyncio
import os
from calendar import timegm
from email.utils import parsedate
from enum import StrEnum
from pathlib import Path
from time import perf_counter, time
from typing import Any

from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_core.runnables import Runnable
from langchain_litellm import ChatLiteLLM
from pydantic import BaseModel, ConfigDict, Field

from vouch.agents.utils import load_prompt
from vouch.logger import get_logger
from vouch.metrics import record_counter, record_duration
from vouch.observability.spans import ATTR_LLM_MODEL, SPAN_LLM_GENERATE, span
from vouch.utils import RetryPolicy, _backoff, _is_retryable

logger = get_logger(__name__)


class Capability(StrEnum):
    """Represent Capability."""

    VISION = "vision"
    JSON_SCHEMA = "json_schema"
    TOOLS = "tools"
    REASONING = "reasoning"


class LLMProfile(BaseModel):
    """Represent LLMProfile."""

    model_config = ConfigDict(extra="forbid")

    model: str
    base_url: str | None = None
    api_key: str | None = None

    capabilities: list[Capability] = Field(default_factory=list)
    timeout_sec: float = Field(default=60, gt=0)
    model_kwargs: dict[str, Any] = Field(default_factory=dict)

    output_model: type[BaseModel] | None = None

    temperature: float = 1.0
    max_tokens: int = 1000

    retry_policy: RetryPolicy = Field(default_factory=RetryPolicy)


def _extract_retry_after(e: Exception) -> float | None:
    """Parse retry-after value from ModelError."""
    response = getattr(e, "response", None)
    if response is None:
        return None

    headers = getattr(response, "headers", None)
    if headers is None:
        return None

    retry_after = headers.get("retry-after") or headers.get("Retry-After")
    if not retry_after:
        return None

    retry_after = retry_after.strip()
    if retry_after.isdigit():
        return float(retry_after)

    t = parsedate(retry_after)
    if t is None:
        return None

    return max(0.0, timegm(t[:6]) - time())


class LLMClient:
    """Represent LLMClient."""

    def __init__(  # noqa: C901
        self,
        profile: LLMProfile,
        system_prompt: Path | str | None = None,
        output_model: type[BaseModel] | None = None,
    ) -> None:
        # Single retry owner: profile.retry_policy (custom loop in ainvoke/stream).
        # LiteLLM retries are always disabled so the two never stack.
        """Initialize the   init   instance."""
        params: dict[str, Any] = {
            "model": profile.model,
            "request_timeout": profile.timeout_sec,
            "max_retries": 0,
            "model_kwargs": profile.model_kwargs,
            "temperature": profile.temperature,
            "max_tokens": profile.max_tokens,
        }

        if profile.base_url:
            params["api_base"] = profile.base_url
            # litellm cannot infer a provider for bare model names (e.g. "minicpm")
            # on OpenAI-compatible endpoints; qualified names keep their own prefix.
            if "/" not in profile.model:  # noqa: SCT101
                params["custom_llm_provider"] = "openai"

        if profile.api_key not in (None, "", "not-required"):
            api_key = os.getenv(profile.api_key)
            if not api_key:
                raise ValueError(f"Missing environment variable: {profile.api_key}")

            params["api_key"] = api_key

        elif profile.base_url:
            # local OpenAI-compatible servers ignore auth, but the openai SDK
            # still requires a non-empty key
            params["api_key"] = "not-required"

        self.profile = profile
        self.output_model = output_model

        if isinstance(system_prompt, Path):
            self.system_prompt = load_prompt(system_prompt)
        elif isinstance(system_prompt, str):
            self.system_prompt = system_prompt
        else:
            self.system_prompt = None

        if self.system_prompt is not None and not self.system_prompt.strip():
            raise ValueError("system_prompt cannot be empty")

        self.base_model = ChatLiteLLM(**params)

        model_runnable: Runnable = self.base_model  # ty: ignore[missing-type-argument]
        if self.output_model is not None:
            model_runnable = self.base_model.with_structured_output(self.output_model)

        if self.system_prompt is not None:
            prompt = ChatPromptTemplate.from_messages(
                [
                    ("system", self.system_prompt),
                    MessagesPlaceholder(variable_name="messages"),
                ]
            )
        else:
            prompt = ChatPromptTemplate.from_messages(
                [
                    MessagesPlaceholder(variable_name="messages"),
                ]
            )
        self.runnable: Runnable = prompt | model_runnable  # noqa: SCT102  # ty: ignore[missing-type-argument]

    def _fail(self, error: Exception, attempt: int, final: bool) -> None:
        logger.error(
            "llm generation failed",
            extra={
                "event": "llm.provider_error",
                "component": "agents.llm",
                "model": self.profile.model,
                "error_category": type(error).__name__,
                "attempt": attempt,
                "outcome": "failure",
                "final": final,
            },
            exc_info=error,
        )

    async def ainvoke(self, messages: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        """Implement the ainvoke operation."""
        policy: RetryPolicy = self.profile.retry_policy
        attempts = policy.max_attempts if policy.enabled else 1
        input_data = {"messages": messages}

        with span(SPAN_LLM_GENERATE, {ATTR_LLM_MODEL: self.profile.model}):
            for attempt in range(attempts):
                started = perf_counter()
                with span(
                    "vouch.llm.attempt",
                    {ATTR_LLM_MODEL: self.profile.model, "vouch.llm.attempt": attempt + 1},
                ) as child:
                    try:
                        result = await self.runnable.ainvoke(input_data, **kwargs)
                        record_counter(
                            "vouch.llm.requests",
                            "LLM requests",
                            attributes={"model": self.profile.model, "outcome": "success"},
                        )
                        return result  # noqa: SCT103
                    except Exception as e:
                        child.set_attribute("error", type(e).__name__)
                        child.record_exception(e)

                        if not _is_retryable(e):
                            record_counter(
                                "vouch.llm.requests",
                                "LLM requests",
                                attributes={"model": self.profile.model, "outcome": "failure"},
                            )
                            self._fail(e, attempt + 1, True)
                            raise

                        if attempt == attempts - 1:
                            record_counter(
                                "vouch.llm.requests",
                                "LLM requests",
                                attributes={"model": self.profile.model, "outcome": "failure"},
                            )
                            self._fail(e, attempt + 1, True)
                            raise

                        wait = _extract_retry_after(e)
                        if wait is None:
                            wait = _backoff(attempt, policy)

                    finally:
                        record_duration(
                            "vouch.llm.duration",
                            "LLM request duration",
                            (perf_counter() - started) * 1000,
                            attributes={"model": self.profile.model},
                        )

                await asyncio.sleep(wait)
        return None  # noqa: SCT102

    async def stream(self, messages: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        """Implement the stream operation."""
        policy: RetryPolicy = self.profile.retry_policy
        attempts = policy.max_attempts if policy.enabled else 1
        input_data = {"messages": messages}

        with span(SPAN_LLM_GENERATE, {ATTR_LLM_MODEL: self.profile.model}):
            for attempt in range(attempts):
                started = False
                attempt_started = perf_counter()
                with span(
                    "vouch.llm.attempt",
                    {ATTR_LLM_MODEL: self.profile.model, "vouch.llm.attempt": attempt + 1},
                ) as child:
                    try:
                        child.set_attribute("attempt", attempt + 1)
                        async for chunk in self.runnable.astream(input_data, **kwargs):  # noqa: SCT101
                            started = True
                            yield chunk
                        record_counter(  # noqa: SCT102
                            "vouch.llm.requests",
                            "LLM requests",
                            attributes={"model": self.profile.model, "outcome": "success"},
                        )
                        return  # noqa: SCT103
                    except Exception as e:
                        child.set_attribute("error", type(e).__name__)
                        child.record_exception(e)

                        if not _is_retryable(e):
                            record_counter(
                                "vouch.llm.requests",
                                "LLM requests",
                                attributes={"model": self.profile.model, "outcome": "failure"},
                            )
                            self._fail(e, attempt + 1, True)
                            raise

                        if started or attempt == attempts - 1:
                            record_counter(
                                "vouch.llm.requests",
                                "LLM requests",
                                attributes={"model": self.profile.model, "outcome": "failure"},
                            )
                            self._fail(e, attempt + 1, True)
                            raise

                        wait = _extract_retry_after(e)
                        if wait is None:
                            wait = _backoff(attempt, policy)

                    finally:
                        record_duration(
                            "vouch.llm.duration",
                            "LLM request duration",
                            (perf_counter() - attempt_started) * 1000,
                            attributes={"model": self.profile.model},
                        )

                await asyncio.sleep(wait)

    def get_model(self) -> ChatLiteLLM:
        """Implement the get model operation."""
        return self.base_model

    def get_system_prompt(self) -> str | None:
        """Implement the get system prompt operation."""
        return self.system_prompt  # ty: ignore[unsound-return]

    def get_output_model(self) -> type[BaseModel] | None:
        """Implement the get output model operation."""
        return self.output_model
