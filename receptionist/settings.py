"""Settings for the receptionist, read from the .env file.

Every other module calls get_settings(). get_settings() reads .env once and
returns the same Settings object on every later call.
"""

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Mapping

from dotenv import dotenv_values

PROJECT_FOLDER = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_FOLDER / ".env"

BACKEND_PROVIDERS = ("openai", "bedrock")


class MissingSettingError(Exception):
    """A required setting is missing or has a value that the code does not accept."""


@dataclass(frozen=True)
class Settings:
    # repr=False keeps the API key out of log lines and error messages.
    openai_api_key: str = field(repr=False)
    live_model: str
    backend_provider: str
    aws_profile: str
    aws_region: str
    bedrock_backend_model: str
    openai_backend_model: str
    tool_adapter: str
    workflow_folder: str


def load_settings(env_file: Path, environ: Mapping[str, str] | None = None) -> Settings:
    """Read the settings from env_file. An environment variable is used only when env_file has no value.

    A value in env_file takes precedence, so an old key exported in a shell profile
    such as ~/.zshrc cannot replace the key in .env.
    Raises MissingSettingError with the name of the first missing setting.
    """
    if environ is None:
        environ = os.environ
    values = dict(environ)
    if Path(env_file).exists():
        values.update({key: value for key, value in dotenv_values(env_file).items() if value and value.strip()})

    def read(name: str, default: str = "") -> str:
        value = values.get(name, "").strip()
        return value or default

    def require(name: str, reason: str) -> str:
        value = read(name)
        if not value:
            raise MissingSettingError(f"The setting {name} is missing from {env_file}. {reason}")
        return value

    api_key = require("OPENAI_API_KEY", "GPT-Live needs an OpenAI API key.")
    provider = read("BACKEND_PROVIDER", "openai").lower()
    if provider not in BACKEND_PROVIDERS:
        raise MissingSettingError(
            f"The setting BACKEND_PROVIDER is '{provider}'. The accepted values are: {', '.join(BACKEND_PROVIDERS)}."
        )

    if provider == "openai":
        openai_backend_model = require("OPENAI_BACKEND_MODEL", "BACKEND_PROVIDER=openai needs a backend model name.")
        bedrock_backend_model = read("BEDROCK_BACKEND_MODEL")
        aws_region = read("AWS_REGION")
    else:
        bedrock_backend_model = require("BEDROCK_BACKEND_MODEL", "BACKEND_PROVIDER=bedrock needs a Bedrock model ID.")
        aws_region = require("AWS_REGION", "BACKEND_PROVIDER=bedrock needs an AWS region.")
        openai_backend_model = read("OPENAI_BACKEND_MODEL")

    return Settings(
        openai_api_key=api_key,
        live_model=read("LIVE_MODEL", "gpt-live-1.1"),
        backend_provider=provider,
        aws_profile=read("AWS_PROFILE", "default"),
        aws_region=aws_region,
        bedrock_backend_model=bedrock_backend_model,
        openai_backend_model=openai_backend_model,
        tool_adapter=read("TOOL_ADAPTER", "placeholder.adapter"),
        workflow_folder=read("WORKFLOW_FOLDER", "placeholder/workflows"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the settings from the project .env file. A missing setting stops the program with a message."""
    try:
        return load_settings(ENV_FILE)
    except MissingSettingError as error:
        raise SystemExit(f"Settings error: {error}") from None
