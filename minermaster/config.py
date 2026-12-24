"""Configuration contains secret references, never secret values in persisted tasks."""
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path


class SecretFilter(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        for name, value in os.environ.items():
            if value and len(value) > 6 and re.search(r"(API_KEY|TOKEN|SECRET)$", name):
                message = message.replace(value, "[REDACTED]")
        record.msg = re.sub(r"Bearer\s+\S+", "Bearer [REDACTED]", message)
        record.args = ()
        return True


@dataclass(frozen=True)
class Settings:
    workspace: Path
    host: str = "127.0.0.1"
    llm_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-flash"
    llm_key_env: str = "DEEPSEEK_API_KEY"
    worker_memory_limit_mb: int = 8192

    @classmethod
    def load(cls):
        limit = int(os.getenv("MINERMASTER_WORKER_MEMORY_MB", "8192"))
        if limit < 128:
            raise ValueError("MINERMASTER_WORKER_MEMORY_MB 必须至少为 128 MiB")
        return cls(Path(os.getenv("MINERMASTER_WORKSPACE", "workspace")).resolve(),
                   llm_url=os.getenv("MINERMASTER_LLM_URL", "https://api.deepseek.com"),
                   llm_model=os.getenv("MINERMASTER_LLM_MODEL", "deepseek-flash"),
                   worker_memory_limit_mb=limit)


def configure_logging():
    logging.basicConfig(level=logging.INFO)
    for handler in logging.getLogger().handlers:
        handler.addFilter(SecretFilter())
