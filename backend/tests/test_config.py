import pytest
from pydantic import ValidationError

from backend.app.config import Settings


def test_key_does_not_enable_live_api():
    settings = Settings(_env_file=None, openai_api_key="test-key-not-a-real-secret")
    assert settings.llm_provider == "fake"
    assert settings.live_api_enabled is False
    assert "test-key-not-a-real-secret" not in repr(settings)


def test_invalid_configuration_does_not_print_key():
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None, openai_api_key="synthetic-secret", live_api_enabled=True)
    assert "synthetic-secret" not in str(exc.value)


@pytest.mark.parametrize(
    "values",
    [
        {"live_api_enabled": True},
        {"app_env": "production"},
        {"run_budget_usd": "26"},
        {"run_budget_usd": "-1"},
        {"max_semantic_attempts": 3},
        {"llm_provider": "openai"},
        {"max_upload_bytes": 0},
        {"intake_lease_seconds": 30, "pdf_timeout_seconds": 30},
        {"intake_max_batch_bytes": 0},
    ],
)
def test_fail_closed(values):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **values)


def test_live_mode_needs_both_switches_key_and_verified_model():
    configured = Settings(
        _env_file=None, llm_provider="openai", live_api_enabled=True, openai_api_key="test-only-key"
    )
    assert configured.openai_model == "gpt-6-luna"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_provider="openai", live_api_enabled=True, openai_api_key="")
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            llm_provider="openai",
            live_api_enabled=True,
            openai_api_key="test-only-key",
            openai_model="unlisted",
        )


@pytest.mark.parametrize("flag", ["grading_worker_enabled", "intake_worker_enabled"])
def test_readonly_recovery_rejects_worker_activation(flag):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, recovery_read_only=True, **{flag: True})
