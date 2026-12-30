from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    app_env: Literal["development", "test", "production"] = "development"
    database_url: SecretStr = SecretStr(
        "postgresql+psycopg://adaptivegrade:local_only@127.0.0.1:5432/adaptivegrade"
    )
    openai_api_key: SecretStr = SecretStr("")
    storage_backend: Literal["local"] = "local"
    storage_root: Path = Path(".local/storage")
    llm_provider: Literal["fake", "openai"] = "fake"
    live_api_enabled: bool = False
    openai_model: str = "gpt-6-luna"
    openai_timeout_seconds: int = Field(default=45, ge=1, le=120)
    openai_max_output_tokens: int = Field(default=4096, ge=256, le=8192)
    openai_max_request_bytes: int = Field(default=65536, ge=1024, le=65536)
    vision_transcription_enabled: bool = False
    openai_vision_model: str = "gpt-6-luna"
    vision_max_output_tokens: int = Field(default=2048, ge=256, le=4096)
    vision_crop_max_pixels: int = Field(default=2000000, ge=10000, le=2000000)
    visual_grading_model: str = "gpt-6-luna"
    visual_verification_model: str = "gpt-6.1-terra"
    visual_final_model: str | None = "gpt-6.2-sol"
    recognition_models: list[str] | None = Field(default=None, min_length=1, max_length=3)
    visual_render_dpi: int = Field(default=250, ge=200, le=300)
    visual_max_images: int = Field(default=6, ge=1, le=8)
    visual_max_attempts: int = Field(default=3, ge=1, le=3)
    visual_max_question_calls: int = Field(default=3, ge=1, le=5)
    dev_auth_enabled: bool = True
    dev_tenant_id: UUID = UUID("00000000-0000-0000-0000-000000000001")
    dev_user_id: UUID = UUID("00000000-0000-0000-0000-000000000002")
    model_tier_1: str = "configure_me"
    model_tier_2: str = "configure_me"
    model_tier_3: str = "configure_me"
    run_budget_usd: Decimal = Field(default=Decimal("5"), gt=0, allow_inf_nan=False)
    monthly_budget_usd: Decimal = Field(default=Decimal("25"), gt=0, allow_inf_nan=False)
    grading_style: Literal["normal", "lenient"] = "normal"
    coding_runner_enabled: bool = False
    coding_runner_image: str = ""
    coding_context: dict | None = None
    typed_economy_mode: bool = False
    grading_routing_policy: Literal["legacy", "selective-v1", "selective-v2"] = "legacy"
    max_semantic_attempts: int = Field(default=2, ge=1, le=2)
    provider_max_concurrency: int = Field(default=4, ge=1, le=32)
    max_upload_bytes: int = Field(default=20 * 1024 * 1024, gt=0)
    max_upload_pages: int = Field(default=100, gt=0)
    pdf_timeout_seconds: int = Field(default=15, ge=1, le=60)
    pdf_max_text_chars: int = Field(default=500000, ge=1000, le=2000000)
    pdf_preview_max_pixels: int = Field(default=2000000, ge=10000, le=4000000)
    image_max_pixels: int = Field(default=40000000, ge=10000, le=40000000)
    preparation_max_bytes: int = Field(default=100 * 1024**2, ge=1024, le=200 * 1024**2)
    preparation_max_image_pixels: int = Field(default=80000000, ge=10000, le=160000000)
    docx_max_uncompressed_bytes: int = Field(default=32 * 1024**2, ge=1024, le=64 * 1024**2)
    intake_worker_enabled: bool = False
    intake_poll_seconds: float = Field(default=1.0, ge=0.1, le=30)
    intake_lease_seconds: int = Field(default=120, ge=30, le=600)
    intake_max_recoveries: int = Field(default=3, ge=1, le=10)
    intake_max_batch_bytes: int = Field(default=200 * 1024 * 1024, gt=0)
    grading_worker_enabled: bool = False
    grading_poll_seconds: float = Field(default=1.0, ge=0.1, le=30)
    grading_lease_seconds: int = Field(default=120, ge=30, le=600)
    grading_max_recoveries: int = Field(default=3, ge=1, le=10)
    backup_root: Path = Path(".local/backups")
    recovery_root: Path = Path(".local/recovery")
    backup_max_bytes: int = Field(default=4 * 1024**3, ge=1024)
    recovery_read_only: bool = False
    recovery_copy_id: UUID | None = None
    retention_days: int = Field(default=30, gt=0)

    @model_validator(mode="after")
    def enforce_stage(self) -> "Settings":
        if self.live_api_enabled != (self.llm_provider == "openai"):
            raise ValueError("OpenAI requires both LLM_PROVIDER=openai and LIVE_API_ENABLED=true")
        if self.live_api_enabled and not self.openai_api_key.get_secret_value().strip():
            raise ValueError("OpenAI mode requires an API key")
        if self.live_api_enabled:
            from backend.app.providers.pricing import load_price

            load_price(self.openai_model)
        if self.vision_transcription_enabled:
            if not self.live_api_enabled:
                raise ValueError("Vision transcription requires explicitly enabled live mode")
            from backend.app.providers.pricing import load_vision_price

            load_vision_price(self.openai_vision_model)
            for model in [
                self.visual_grading_model,
                self.visual_verification_model,
                self.visual_final_model,
                *(self.recognition_models or []),
            ]:
                if model:
                    load_vision_price(model)
        if self.intake_lease_seconds <= self.pdf_timeout_seconds + 10:
            raise ValueError("Intake lease must exceed the PDF timeout by more than 10 seconds")
        if self.recovery_read_only and (
            self.live_api_enabled
            or self.vision_transcription_enabled
            or self.grading_worker_enabled
            or self.intake_worker_enabled
        ):
            raise ValueError("Read-only recovery copies require paid features and workers disabled")
        if self.app_env == "production":
            raise ValueError(
                "Production auth and deployment are not implemented; use local demo mode"
            )
        if self.run_budget_usd > self.monthly_budget_usd:
            raise ValueError("Run budget cannot exceed monthly budget")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
