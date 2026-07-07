from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "CodeAgent Backend"
    app_version: str = "0.1.0"
    database_type: str = "mysql"
    database_host: str = "localhost"
    database_port: int = 3306
    database_user: str = "codeagent"
    database_password: str = "change_me"
    database_name: str = "codeagent_dev"
    database_url: str | None = None
    redis_enable: bool = False
    redis_host: str = "127.0.0.1"
    redis_port: int = 6379
    redis_user: str = ""
    redis_password: str = ""
    redis_db_name: int = 2
    agent_workspace_root: str | None = None

    # Backward-compatible model configuration. New code should prefer role-based
    # properties below, but these fields remain valid as the default strong model.
    openai_base_url: str = "https://api.deepseek.com"
    openai_api_key: str = ""
    openai_model: str = "deepseek-chat"
    openai_timeout_seconds: int = 30
    openai_max_retries: int = 2

    # Model tiers. The code reads these positions instead of hard-coding model names.
    strong_model_base_url: str = ""
    strong_model_api_key: str = ""
    strong_model_model: str = ""
    strong_model_timeout_seconds: int | None = None
    strong_model_max_retries: int | None = None
    weak_model_base_url: str = ""
    weak_model_api_key: str = ""
    weak_model_model: str = ""
    weak_model_timeout_seconds: int | None = None
    weak_model_max_retries: int | None = None

    # Role-specific overrides. Leave empty to inherit from the strong/weak tiers.
    agent_model_base_url: str = ""
    agent_model_api_key: str = ""
    agent_model_model: str = ""
    agent_model_timeout_seconds: int | None = None
    agent_model_max_retries: int | None = None
    intent_model_base_url: str = ""
    intent_model_api_key: str = ""
    intent_model_model: str = ""
    intent_model_timeout_seconds: int | None = None
    intent_model_max_retries: int | None = None
    intent_model_enable: bool = True
    summary_model_base_url: str = ""
    summary_model_api_key: str = ""
    summary_model_model: str = ""
    summary_model_timeout_seconds: int | None = None
    summary_model_max_retries: int | None = None
    memory_selector_enable: bool = True
    memory_selector_model_base_url: str = ""
    memory_selector_model_api_key: str = ""
    memory_selector_model_model: str = ""
    memory_selector_model_timeout_seconds: int | None = None
    memory_selector_model_max_retries: int | None = None
    memory_extractor_enable: bool = True
    memory_extractor_model_base_url: str = ""
    memory_extractor_model_api_key: str = ""
    memory_extractor_model_model: str = ""
    memory_extractor_model_timeout_seconds: int | None = None
    memory_extractor_model_max_retries: int | None = None
    agent_max_steps: int = 6
    agent_run_timeout_seconds: int = 60
    agent_context_token_budget: int = 100000
    agent_context_recent_messages: int = 6
    context_reserved_output_tokens: int = 20000
    autocompact_buffer_tokens: int = 13000
    autocompact_warning_ratio: float = 0.80
    autocompact_blocking_ratio: float = 0.95
    context_snip_enable: bool = True
    context_snip_min_rounds: int = 8
    context_snip_preserve_recent_rounds: int = 4
    context_snip_max_rounds: int = 6
    context_microcompact_enable: bool = True
    context_microcompact_preserve_recent_tool_results: int = 4
    post_compact_max_files_to_restore: int = 5
    post_compact_max_tokens_per_file: int = 5000
    post_compact_token_budget: int = 50000
    post_compact_max_skills_to_restore: int = 3
    post_compact_max_tokens_per_skill: int = 5000
    post_compact_skills_token_budget: int = 25000
    post_compact_max_attachments_to_restore: int = 5
    memory_dir: str | None = None
    web_search_provider: str = "endpoint"
    web_search_endpoint: str = ""
    tavily_api_key: str = ""
    tavily_search_endpoint: str = "https://api.tavily.com/search"
    tavily_search_depth: str = "basic"
    tavily_max_results: int = 5
    cors_origins: list[str] = [
        "http://localhost:15173",
        "http://127.0.0.1:15173",
        "http://localhost:15174",
        "http://127.0.0.1:15174",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    model_config = SettingsConfigDict(
        env_prefix="CODEAGENT_",
        env_file=(".env.dev", ".env"),
        env_file_encoding="utf-8",
    )

    @property
    def effective_openai_api_key(self) -> str:
        return self._clean_api_key(self.openai_api_key)

    @property
    def agent_model_base(self) -> str:
        return self.agent_model_base_url or self.strong_model_base_url or self.openai_base_url

    @property
    def agent_model_key(self) -> str:
        return (
            self._clean_api_key(self.agent_model_api_key)
            or self._clean_api_key(self.strong_model_api_key)
            or self.effective_openai_api_key
        )

    @property
    def agent_model_name(self) -> str:
        return self.agent_model_model or self.strong_model_model or self.openai_model

    @property
    def agent_model_timeout(self) -> int:
        return (
            self.agent_model_timeout_seconds
            or self.strong_model_timeout_seconds
            or self.openai_timeout_seconds
        )

    @property
    def agent_model_retries(self) -> int:
        return (
            self.agent_model_max_retries
            if self.agent_model_max_retries is not None
            else self.strong_model_max_retries
            if self.strong_model_max_retries is not None
            else self.openai_max_retries
        )

    @property
    def intent_model_base(self) -> str:
        return self.intent_model_base_url or self.weak_model_base_url or self.agent_model_base

    @property
    def intent_model_key(self) -> str:
        return (
            self._clean_api_key(self.intent_model_api_key)
            or self._clean_api_key(self.weak_model_api_key)
            or self.agent_model_key
        )

    @property
    def intent_model_name(self) -> str:
        return self.intent_model_model or self.weak_model_model or self.agent_model_name

    @property
    def intent_model_timeout(self) -> int:
        return (
            self.intent_model_timeout_seconds
            or self.weak_model_timeout_seconds
            or min(self.agent_model_timeout, 10)
        )

    @property
    def intent_model_retries(self) -> int:
        if self.intent_model_max_retries is not None:
            return self.intent_model_max_retries
        if self.weak_model_max_retries is not None:
            return self.weak_model_max_retries
        return min(self.agent_model_retries, 1)

    @property
    def summary_model_base(self) -> str:
        return self.summary_model_base_url or self.weak_model_base_url or self.agent_model_base

    @property
    def summary_model_key(self) -> str:
        return (
            self._clean_api_key(self.summary_model_api_key)
            or self._clean_api_key(self.weak_model_api_key)
        )

    @property
    def summary_model_name(self) -> str:
        return self.summary_model_model or self.weak_model_model or self.agent_model_name

    @property
    def summary_model_timeout(self) -> int:
        return (
            self.summary_model_timeout_seconds
            or self.weak_model_timeout_seconds
            or self.agent_model_timeout
        )

    @property
    def summary_model_retries(self) -> int:
        if self.summary_model_max_retries is not None:
            return self.summary_model_max_retries
        if self.weak_model_max_retries is not None:
            return self.weak_model_max_retries
        return self.agent_model_retries

    @property
    def memory_selector_model_base(self) -> str:
        return self.memory_selector_model_base_url or self.strong_model_base_url or self.agent_model_base

    @property
    def memory_selector_model_key(self) -> str:
        return (
            self._clean_api_key(self.memory_selector_model_api_key)
            or self._clean_api_key(self.strong_model_api_key)
            or self.agent_model_key
        )

    @property
    def memory_selector_model_name(self) -> str:
        return self.memory_selector_model_model or self.strong_model_model or self.agent_model_name

    @property
    def memory_selector_model_timeout(self) -> int:
        return (
            self.memory_selector_model_timeout_seconds
            or self.strong_model_timeout_seconds
            or self.agent_model_timeout
        )

    @property
    def memory_selector_model_retries(self) -> int:
        if self.memory_selector_model_max_retries is not None:
            return self.memory_selector_model_max_retries
        if self.strong_model_max_retries is not None:
            return self.strong_model_max_retries
        return self.agent_model_retries

    @property
    def memory_extractor_model_base(self) -> str:
        return self.memory_extractor_model_base_url or self.weak_model_base_url or self.agent_model_base

    @property
    def memory_extractor_model_key(self) -> str:
        return (
            self._clean_api_key(self.memory_extractor_model_api_key)
            or self._clean_api_key(self.weak_model_api_key)
        )

    @property
    def memory_extractor_model_name(self) -> str:
        return self.memory_extractor_model_model or self.weak_model_model or self.agent_model_name

    @property
    def memory_extractor_model_timeout(self) -> int:
        return (
            self.memory_extractor_model_timeout_seconds
            or self.weak_model_timeout_seconds
            or min(self.agent_model_timeout, 12)
        )

    @property
    def memory_extractor_model_retries(self) -> int:
        if self.memory_extractor_model_max_retries is not None:
            return self.memory_extractor_model_max_retries
        if self.weak_model_max_retries is not None:
            return self.weak_model_max_retries
        return min(self.agent_model_retries, 1)

    @staticmethod
    def _clean_api_key(value: str) -> str:
        if value.strip() in {"", "your_api_key", "sk-xxx"}:
            return ""
        return value.strip()

    @property
    def sqlalchemy_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        if self.database_type == "mysql":
            return (
                "mysql+pymysql://"
                f"{self.database_user}:{self.database_password}"
                f"@{self.database_host}:{self.database_port}/{self.database_name}"
                "?charset=utf8mb4"
            )
        return "sqlite:///./storage/codeagent.db"


settings = Settings()
