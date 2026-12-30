"""Versioned prompt registry for the investigation agent."""

from agents.prompts.v1 import (
    PROMPT_VERSION,
    SYSTEM_PROMPT_V1,
    build_analysis_messages,
    build_analysis_user_prompt,
    wrap_untrusted,
)

__all__ = [
    "PROMPT_VERSION",
    "SYSTEM_PROMPT_V1",
    "build_analysis_messages",
    "build_analysis_user_prompt",
    "wrap_untrusted",
]
