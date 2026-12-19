"""Tests for receptionist/settings.py. The tests read sample .env files in a temporary folder."""

import pytest

from receptionist import settings as settings_module
from receptionist.settings import MissingSettingError, Settings, get_settings, load_settings

FULL_ENV = """
OPENAI_API_KEY=sk-test-123
LIVE_MODEL=gpt-live-1.1
LIVE_VOICE=marin
BACKEND_PROVIDER=bedrock
AWS_PROFILE=work
AWS_REGION=eu-west-1
BEDROCK_BACKEND_MODEL=openai.gpt-oss-120b-1:0
OPENAI_BACKEND_MODEL=gpt-6-luna
OPENAI_REASONING_EFFORT=low
SECTOR=primary_care
"""


def write_env(tmp_path, text):
    path = tmp_path / ".env"
    path.write_text(text)
    return path


def test_reads_every_setting(tmp_path):
    result = load_settings(write_env(tmp_path, FULL_ENV), environ={})
    assert result == Settings(
        openai_api_key="sk-test-123",
        live_model="gpt-live-1.1",
        backend_provider="bedrock",
        aws_profile="work",
        aws_region="eu-west-1",
        bedrock_backend_model="openai.gpt-oss-120b-1:0",
        openai_backend_model="gpt-6-luna",
        openai_reasoning_effort="low",
        sector="primary_care",
        live_voice="marin",
    )


def test_optional_settings_use_defaults(tmp_path):
    result = load_settings(write_env(tmp_path, "OPENAI_API_KEY=sk-test\nOPENAI_BACKEND_MODEL=gpt-6-luna\n"), environ={})
    assert result.live_model == "gpt-live-1.1"
    assert result.backend_provider == "openai"
    assert result.sector == "dental"
    assert result.openai_reasoning_effort == "none"


def test_without_a_live_voice_the_setting_is_empty(tmp_path):
    result = load_settings(write_env(tmp_path, "OPENAI_API_KEY=sk-test\nOPENAI_BACKEND_MODEL=gpt-6-luna\nLIVE_VOICE=\n"), environ={})
    assert result.live_voice == ""


def test_reasoning_effort_is_read_in_lower_case(tmp_path):
    text = "OPENAI_API_KEY=sk-test\nOPENAI_BACKEND_MODEL=gpt-6-luna\nOPENAI_REASONING_EFFORT=Medium\n"
    result = load_settings(write_env(tmp_path, text), environ={})
    assert result.openai_reasoning_effort == "medium"


def test_unknown_reasoning_effort_names_the_setting(tmp_path):
    text = "OPENAI_API_KEY=sk-test\nOPENAI_BACKEND_MODEL=gpt-6-luna\nOPENAI_REASONING_EFFORT=fastest\n"
    with pytest.raises(MissingSettingError, match="OPENAI_REASONING_EFFORT"):
        load_settings(write_env(tmp_path, text), environ={})


def test_settings_without_a_reasoning_effort_use_none():
    """Tests and other code that build a Settings record without the field get the default "none"."""
    result = Settings(
        openai_api_key="sk-test", live_model="gpt-live-1.1", backend_provider="openai", aws_profile="default",
        aws_region="", bedrock_backend_model="", openai_backend_model="gpt-6-luna",
        sector="dental",
    )
    assert result.openai_reasoning_effort == "none"


def test_env_file_value_takes_precedence_over_environment_variable(tmp_path):
    result = load_settings(write_env(tmp_path, FULL_ENV), environ={"OPENAI_API_KEY": "sk-old-shell-key", "LIVE_MODEL": "gpt-live-1"})
    assert result.openai_api_key == "sk-test-123"
    assert result.live_model == "gpt-live-1.1"


def test_environment_variable_fills_a_value_missing_from_env_file(tmp_path):
    text = "OPENAI_API_KEY=\nOPENAI_BACKEND_MODEL=gpt-6-luna\n"
    result = load_settings(write_env(tmp_path, text), environ={"OPENAI_API_KEY": "sk-from-shell", "LIVE_MODEL": "gpt-live-1"})
    assert result.openai_api_key == "sk-from-shell"
    assert result.live_model == "gpt-live-1"


@pytest.mark.parametrize("text", ["", "OPENAI_API_KEY=\n", "OPENAI_API_KEY=   \n"])
def test_missing_api_key_names_the_setting(tmp_path, text):
    with pytest.raises(MissingSettingError, match="OPENAI_API_KEY"):
        load_settings(write_env(tmp_path, text), environ={})


def test_openai_backend_requires_openai_backend_model(tmp_path):
    with pytest.raises(MissingSettingError, match="OPENAI_BACKEND_MODEL"):
        load_settings(write_env(tmp_path, "OPENAI_API_KEY=sk\nBACKEND_PROVIDER=openai\n"), environ={})


def test_bedrock_backend_requires_bedrock_model_and_region(tmp_path):
    with pytest.raises(MissingSettingError, match="BEDROCK_BACKEND_MODEL"):
        load_settings(write_env(tmp_path, "OPENAI_API_KEY=sk\nBACKEND_PROVIDER=bedrock\nAWS_REGION=us-east-1\n"), environ={})
    with pytest.raises(MissingSettingError, match="AWS_REGION"):
        load_settings(write_env(tmp_path, "OPENAI_API_KEY=sk\nBACKEND_PROVIDER=bedrock\nBEDROCK_BACKEND_MODEL=m\n"), environ={})


def test_unknown_backend_provider_names_the_setting(tmp_path):
    with pytest.raises(MissingSettingError, match="BACKEND_PROVIDER"):
        load_settings(write_env(tmp_path, "OPENAI_API_KEY=sk\nBACKEND_PROVIDER=azure\n"), environ={})


def test_get_settings_stops_the_server_with_the_setting_name(tmp_path, monkeypatch):
    settings_module.get_settings.cache_clear()
    monkeypatch.setattr(settings_module, "ENV_FILE", write_env(tmp_path, ""))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(SystemExit) as stop:
        get_settings()
    assert "OPENAI_API_KEY" in str(stop.value.code)
    settings_module.get_settings.cache_clear()


def test_get_settings_returns_the_same_object_each_time(tmp_path, monkeypatch):
    settings_module.get_settings.cache_clear()
    monkeypatch.setattr(settings_module, "ENV_FILE", write_env(tmp_path, FULL_ENV))
    assert get_settings() is get_settings()
    settings_module.get_settings.cache_clear()


def test_repr_hides_the_api_key(tmp_path):
    result = load_settings(write_env(tmp_path, FULL_ENV), environ={})
    assert "sk-test-123" not in repr(result)
