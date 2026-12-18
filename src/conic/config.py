from pathlib import Path

from pydantic import Field, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigError(Exception):
    pass


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    project_root: str = Field(alias="PROJECT_ROOT")
    discord_bot_token: str = Field(alias="DISCORD_BOT_TOKEN")
    openrouter_api_key: str = Field(alias="OPENROUTER_API_KEY")
    openrouter_model: str = Field(default="anthropic/claude-sonnet-4.5", alias="OPENROUTER_MODEL")
    openrouter_provider_blacklist: str = Field(default="", alias="OPENROUTER_PROVIDER_BLACKLIST")
    experiential_api_key: str = Field(default="", alias="EXPERIENTIAL_LABS_API_KEY")
    experiential_model: str = Field(default="", alias="EXPERIENTIAL_LABS_MODEL")
    nano_gpt_api_key: str = Field(default="", alias="NANO_GPT_API_KEY")
    nano_gpt_model: str = Field(default="", alias="NANO_GPT_MODEL")
    venice_api_key: str = Field(default="", alias="VENICE_API_KEY")
    venice_model: str = Field(default="", alias="VENICE_MODEL")
    image_provider: str = Field(default="fal", alias="IMAGE_PROVIDER")
    fal_key: str = Field(default="", alias="FAL_KEY")
    wiro_key: str = Field(default="", alias="WIRO_KEY")
    wiro_secret: str = Field(default="", alias="WIRO_SECRET")
    venice_image_model: str = Field(default="seedream-v5-pro", alias="VENICE_IMAGE_MODEL")
    venice_edit_model: str = Field(default="seedream-v5-pro-edit", alias="VENICE_EDIT_MODEL")
    wiro_image_model: str = Field(default="bytedance/seedream-5-5-uncensored-advanced", alias="WIRO_IMAGE_MODEL")
    wiro_edit_model: str = Field(default="", alias="WIRO_EDIT_MODEL")
    workspace_root: str = Field(default="", alias="WORKSPACE_ROOT")
    duckdb_path: str = Field(default="", alias="DUCKDB_PATH")
    plugins_config_path: str = Field(default="", alias="PLUGINS_CONFIG_PATH")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    project_name: str = Field(default="Conic", alias="PROJECT_NAME")
    tavily_api_key: str = Field(default="", alias="TAVILY_API_KEY")
    firecrawl_api_key: str = Field(default="", alias="FIRECRAWL_API_KEY")

    @model_validator(mode="after")
    def _resolve_paths(self):
        root = Path(self.project_root)
        if not self.workspace_root:
            object.__setattr__(self, "workspace_root", str(root / "workspace"))
        if not self.duckdb_path:
            object.__setattr__(self, "duckdb_path", str(root / "data" / "conic.duckdb"))
        if not self.plugins_config_path:
            object.__setattr__(self, "plugins_config_path", str(root / "config" / "plugins.yaml"))
        return self


def _raise_config_error(exc: ValidationError) -> None:
    missing = [e["loc"][0] for e in exc.errors() if e["type"] == "missing"]
    if missing:
        raise ConfigError(f"missing required environment variable: {missing[0]}") from exc
    raise ConfigError(str(exc)) from exc


def load_config(env: dict[str, str] | None = None) -> Config:
    try:
        if env is not None:
            return Config(_env_file=None, **env)
        return Config()
    except ValidationError as exc:
        _raise_config_error(exc)
