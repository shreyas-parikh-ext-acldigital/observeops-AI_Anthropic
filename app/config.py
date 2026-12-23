"""Central configuration. All values come from env vars / .env (prefix OBSERVEOPS_ unless an alias is given)."""
from __future__ import annotations
import json
from functools import lru_cache
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
from typing import Optional
=======
from typing import Literal, Optional
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
from typing import Optional
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
from typing import Literal, Optional
=======
from typing import Optional
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def _csv(v: str) -> list[str]:
    return [x.strip() for x in v.split(",") if x.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OBSERVEOPS_", env_file=".env", extra="ignore", populate_by_name=True)

    # --- core ---
    tz: str = "UTC"                       # timezone used to interpret "yesterday", "today", and to display times
    auth_disabled: bool = False           # dev only. When False every request needs X-API-Key
    api_keys: str = "{}"                  # JSON {"<key>": {"user": "alice", "integrations": ["*"], "admin": false}}
    data_dir: str = "./data"
    cache_ttl: int = 60
    http_timeout: float = 20.0
    http_retries: int = 2
    tool_timeout: float = 45.0
    max_rows: int = 500
    service_map: str = "{}"               # JSON {"api-gateway": ["lambda-orders"], ...} upstream -> downstream
    known_services: str = ""              # comma list, helps entity extraction
    rag_enabled: bool = True

    # --- datadog ---
    dd_api_key: Optional[SecretStr] = Field(None, validation_alias="DD_API_KEY")
    dd_app_key: Optional[SecretStr] = Field(None, validation_alias="DD_APP_KEY")
    dd_site: str = Field("datadoghq.com", validation_alias="DD_SITE")
    # --- jira / confluence ---
    jira_base_url: Optional[str] = Field(None, validation_alias="JIRA_BASE_URL")
    jira_email: Optional[str] = Field(None, validation_alias="JIRA_EMAIL")
    jira_api_token: Optional[SecretStr] = Field(None, validation_alias="JIRA_API_TOKEN")
    confluence_base_url: Optional[str] = Field(None, validation_alias="CONFLUENCE_BASE_URL")
    confluence_email: Optional[str] = Field(None, validation_alias="CONFLUENCE_EMAIL")
    confluence_api_token: Optional[SecretStr] = Field(None, validation_alias="CONFLUENCE_API_TOKEN")
    # --- grafana ---
    grafana_url: Optional[str] = Field(None, validation_alias="GRAFANA_URL")
    grafana_token: Optional[SecretStr] = Field(None, validation_alias="GRAFANA_TOKEN")
    # --- twilio ---
    twilio_account_sid: Optional[str] = Field(None, validation_alias="TWILIO_ACCOUNT_SID")
    twilio_auth_token: Optional[SecretStr] = Field(None, validation_alias="TWILIO_AUTH_TOKEN")
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
    # --- aws (boto3 default credential chain; set region to enable) ---
    aws_region: Optional[str] = Field(None, validation_alias=AliasChoices("AWS_REGION", "AWS_DEFAULT_REGION"))
    # Explicit credentials are read from .env and passed to boto3 directly (a .env file does NOT populate os.environ).
    # Precedence: AWS_PROFILE > access keys > boto3 default chain (instance/task role, SSO...). AWS_ROLE_ARN assumes a read-only role on top.
    aws_profile: Optional[str] = Field(None, validation_alias="AWS_PROFILE")
<<<<<<< HEAD
=======
=======
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
    # --- aws (boto3 credentials; set region to enable) ---
    aws_region: Optional[str] = Field(None, validation_alias=AliasChoices("AWS_REGION", "AWS_DEFAULT_REGION"))
    aws_auth_method: Literal["auto", "profile", "keys", "default"] = Field("auto", validation_alias="AWS_AUTH_METHOD")
    aws_profile: Optional[str] = Field(None, validation_alias="AWS_PROFILE")
    # Explicit credentials are read from .env and passed to boto3 directly (a .env file does NOT populate os.environ).
<<<<<<< HEAD
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
=======
    # --- aws (boto3 default credential chain; set region to enable) ---
    aws_region: Optional[str] = Field(None, validation_alias=AliasChoices("AWS_REGION", "AWS_DEFAULT_REGION"))
    # Explicit credentials are read from .env and passed to boto3 directly (a .env file does NOT populate os.environ).
    # Precedence: AWS_PROFILE > access keys > boto3 default chain (instance/task role, SSO...). AWS_ROLE_ARN assumes a read-only role on top.
    aws_profile: Optional[str] = Field(None, validation_alias="AWS_PROFILE")
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
    aws_access_key_id: Optional[str] = Field(None, validation_alias="AWS_ACCESS_KEY_ID")
    aws_secret_access_key: Optional[SecretStr] = Field(None, validation_alias="AWS_SECRET_ACCESS_KEY")
    aws_session_token: Optional[SecretStr] = Field(None, validation_alias="AWS_SESSION_TOKEN")
    aws_role_arn: Optional[str] = Field(None, validation_alias="AWS_ROLE_ARN")
    aws_external_id: Optional[str] = Field(None, validation_alias="AWS_EXTERNAL_ID")
    # --- azure (service principal with Reader + Monitoring Reader + Cost Management Reader [+ Log Analytics Reader]) ---
    azure_tenant_id: Optional[str] = Field(None, validation_alias="AZURE_TENANT_ID")
    azure_client_id: Optional[str] = Field(None, validation_alias="AZURE_CLIENT_ID")
    azure_client_secret: Optional[SecretStr] = Field(None, validation_alias="AZURE_CLIENT_SECRET")
    azure_subscription_id: Optional[str] = Field(None, validation_alias="AZURE_SUBSCRIPTION_ID")
    azure_log_workspace_id: Optional[str] = Field(None, validation_alias="AZURE_LOG_ANALYTICS_WORKSPACE_ID")
    # --- mongodb ---
    mongo_uri: Optional[SecretStr] = Field(None, validation_alias="MONGO_URI")
    mongo_allowed: str = "{}"             # JSON {"db": ["collection", ...]}  (allowlist; empty => nothing readable)
    # --- kubernetes ---
    k8s_enabled: bool = False
    k8s_namespaces: str = ""              # optional allowlist, comma separated

    # --- LLM ---
    gemini_api_key: Optional[SecretStr] = Field(None, validation_alias="GEMINI_API_KEY")
    gemini_base_url: str = "https://generativelanguage.googleapis.com"
    gemini_models: str = "gemini-3.8-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite"
    ollama_url: str = Field("http://localhost:11434", validation_alias="OLLAMA_URL")
    ollama_models: str = "qwen2.5:3b,qwen2.5:7b,llama3.1:8b"
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
    copilot_github_token: Optional[SecretStr] = Field(None, validation_alias="COPILOT_GITHUB_TOKEN")
    copilot_models: str = Field("gpt-4.1", validation_alias="COPILOT_MODELS")
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
    copilot_github_token: Optional[SecretStr] = Field(None, validation_alias="COPILOT_GITHUB_TOKEN")
    copilot_models: str = Field("gpt-4.1", validation_alias="COPILOT_MODELS")
=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
    # Smart routing. hybrid|auto|paid|free|local|builtin  (see README "LLM_MODE")
    llm_mode: str = Field("hybrid", validation_alias=AliasChoices("LLM_MODE", "OBSERVEOPS_LLM_MODE"))
    allow_paid: bool = Field(False, validation_alias="LLM_ALLOW_PAID")            # hybrid/auto may use paid models only if true; mode=paid implies it
    gemini_tier: str = Field("free", validation_alias="GEMINI_TIER")              # free|paid : how Gemini usage is billed for YOUR key
    paid_base_url: Optional[str] = Field(None, validation_alias="PAID_LLM_BASE_URL")   # any OpenAI-compatible /v1/chat/completions endpoint
    paid_api_key: Optional[SecretStr] = Field(None, validation_alias="PAID_LLM_API_KEY")
    paid_models: str = Field("", validation_alias="PAID_LLM_MODELS")
    # Cloud data policy: what may leave your network in a prompt to a cloud model.
    #   redacted = secrets/emails/IPs/phones masked (default) | none = cloud models never see incident data | (sources listed below are never sent)
    cloud_data_policy: str = Field("redacted", validation_alias="LLM_CLOUD_DATA_POLICY")
    cloud_blocked_sources: str = Field("", validation_alias="LLM_CLOUD_BLOCKED_SOURCES")   # e.g. "jira,mongodb"
    quota_cooldown: float = 3600.0
    quality_judge: bool = Field(False, validation_alias="LLM_QUALITY_JUDGE")      # optional second-model judge for RCA (can only downgrade)
    quality_max_attempts: int = 3
    followup_max_age: int = 900           # seconds before stored investigation evidence is considered stale
    llm_timeout: float = 60.0
    llm_retries: int = 1
    llm_cooldown: float = 60.0

    # --- RAG ---
    qdrant_url: Optional[str] = Field(None, validation_alias="QDRANT_URL")
    qdrant_api_key: Optional[SecretStr] = Field(None, validation_alias="QDRANT_API_KEY")
    embed_provider: str = Field("fastembed", validation_alias="EMBED_PROVIDER")           # fastembed | ollama
    embed_model: str = Field("BAAI/bge-small-en-v1.5", validation_alias=AliasChoices("EMBED_MODEL", "OBSERVEOPS_EMBED_MODEL"))
    ollama_embed_model: str = Field("nomic-embed-text", validation_alias="OLLAMA_EMBED_MODEL")
    embed_allow_hash_fallback: bool = True   # if the chosen provider is unavailable, use a flagged lexical-hash index instead of nothing
    rag_rerank: bool = True
    rag_confluence_cql: str = 'label = "runbook" OR title ~ "runbook" OR title ~ "RCA"'
    rag_jira_jql: str = "statusCategory = Done AND issuetype in (Incident, Bug) ORDER BY updated DESC"

    # helpers
    def parsed_api_keys(self) -> dict:
        return json.loads(self.api_keys or "{}")

    def parsed_service_map(self) -> dict[str, list[str]]:
        return json.loads(self.service_map or "{}")

    def parsed_mongo_allowed(self) -> dict[str, list[str]]:
        return json.loads(self.mongo_allowed or "{}")

    def services(self) -> list[str]:
        s = set(_csv(self.known_services))
        for up, downs in self.parsed_service_map().items():
            s.add(up); s.update(downs)
        return sorted(s)

    def blocked_sources(self) -> set[str]:
        return {x.strip().lower() for x in self.cloud_blocked_sources.split(",") if x.strip()}

    def paid_model_list(self) -> list[str]:
        return _csv(self.paid_models)

    def gemini_model_list(self) -> list[str]:
        return _csv(self.gemini_models)

    def ollama_model_list(self) -> list[str]:
        return _csv(self.ollama_models)

<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
    def copilot_model_list(self) -> list[str]:
        return _csv(self.copilot_models)

>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
    def copilot_model_list(self) -> list[str]:
        return _csv(self.copilot_models)

=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df

@lru_cache
def get_settings() -> Settings:
    return Settings()
