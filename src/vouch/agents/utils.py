from pathlib import Path

import frontmatter
from langchain_core.prompts import ChatPromptTemplate
from vouch.logger import get_logger

logger = get_logger(__name__)

def load_prompt(path: Path, **kwargs):
    try:
        document = frontmatter.load(path)

        # Role prompts carry per-run placeholders ({investigation_id}, {task}, ...)
        # that are injected via messages at invoke time; only format when the
        # caller actually supplies values.
        if not kwargs:
            return document.content

        prompt = ChatPromptTemplate.from_messages([
            ("system", document.content)
        ])

        return prompt.format(**kwargs)
    except Exception as e:
        logger.exception("Prompt loading failed", extra={"event": "prompt.load_failed", "component": "agents", "path": str(path), "error_category": type(e).__name__, "outcome": "failure"})
        raise
