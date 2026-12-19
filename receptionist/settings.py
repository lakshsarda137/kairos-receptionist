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

# The reasoning effort values of the installed OpenAI Python package (openai/types/shared/reasoning_effort.py).
# A model accepts only some of the values. The OpenAI models page lists "none" for gpt-6-luna.
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
DEFAULT_REASONING_EFFORT = "none"

# The sector when .env has no SECTOR value. receptionist/sector.py checks the name and the sector folder.
DEFAULT_SECTOR = "dental"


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
    # The reasoning effort of each request to the OpenAI backend model. The Bedrock backend does not use the value.
    openai_reasoning_effort: str = DEFAULT_REASONING_EFFORT
    # The name of the sector folder in sectors/. The sector folder sets the greeting, the sector prompts,
    # the emergency rules, the tool adapter module and the workflow folder.
    sector: str = DEFAULT_SECTOR
    # The voice of GPT-Live, sent as audio.output.voice. With an empty value, the server sends no voice,
    # and OpenAI uses the default voice "marin". The OpenAI Sessions guide lists the voice names.
    live_voice: str = ""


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

    reasoning_effort = read("OPENAI_REASONING_EFFORT", DEFAULT_REASONING_EFFORT).lower()
    if reasoning_effort not in REASONING_EFFORTS:
        raise MissingSettingError(
            f"The setting OPENAI_REASONING_EFFORT is '{reasoning_effort}'. The accepted values are: {', '.join(REASONING_EFFORTS)}."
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
        openai_reasoning_effort=reasoning_effort,
        sector=read("SECTOR", DEFAULT_SECTOR),
        live_voice=read("LIVE_VOICE"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the settings from the project .env file. A missing setting stops the program with a message."""
    try:
        return load_settings(ENV_FILE)
    except MissingSettingError as error:
        raise SystemExit(f"Settings error: {error}") from None
