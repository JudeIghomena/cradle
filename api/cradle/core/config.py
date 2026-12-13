"""Settings read from the environment. Values live in Railway variables and a local .env, never in code."""

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Literal["local", "test", "staging", "production"] = "local"
    database_url: str

    # Signs session JWTs and the short lived sign in cookie.
    jwt_secret: SecretStr = Field(min_length=32)
    # Proves a request came through the Cloudflare Worker.
    proxy_shared_secret: SecretStr = Field(min_length=32)

    # Public hostnames. The host a request arrives on decides user or admin scope.
    app_host: str
    admin_host: str

    google_client_id: str
    # Sign in attempts allowed per client IP in each 15 minute window.
    auth_attempts_per_window: int = Field(default=10, ge=1, le=1000)
    google_client_secret: SecretStr

    # Dedicated admin Google accounts. Changed in Railway, never from the console.
    admin_emails: Annotated[frozenset[str], NoDecode] = frozenset()
    # Most netops admins: owners (ADMIN_EMAILS) plus admins added in the portal.
    admins_max: int = Field(default=10, ge=1, le=100)
    # Admin writes (limits, suspensions, admin changes) per admin per minute.
    admin_writes_per_minute: int = Field(default=30, ge=1, le=1000)
    # Profile photo requests per person per minute (a list page shows one per row).
    avatars_per_minute: int = Field(default=300, ge=1, le=10_000)
    signup_mode: Literal["open", "invite"] = "open"
    daily_question_cap: int = Field(default=50, ge=0, le=10_000)
    # Greetings, help, thanks and clarify cards that do not count toward the cap, per person per UTC day.
    free_turns_per_day: int = Field(default=30, ge=0, le=10_000)
    chat_per_minute: int = Field(default=30, ge=1, le=1000)
    # Answers streaming at once per user; each holds provider calls and, briefly, database connections.
    chat_concurrent: int = Field(default=2, ge=1, le=20)
    # Searches per minute per person: each costs one embedding call, never an answer.
    search_per_minute: int = Field(default=30, ge=1, le=1000)
    # Conversations whose newest message is older than this are deleted by the daily retention job.
    conversation_retention_days: int = Field(default=30, ge=1, le=3650)
    # Audit log entries older than this are deleted by the same daily job (the only deletion allowed).
    audit_retention_days: int = Field(default=365, ge=30, le=3650)
    # Shown on the netops library storage card as the allowance the stored files are measured against.
    storage_cap_gb: int = Field(default=50, ge=1, le=100_000)
    # Uploads cost parsing, storage and paid embeddings, so they are limited like questions.
    uploads_per_hour: int = Field(default=10, ge=1, le=1000)
    documents_per_user: int = Field(default=50, ge=1, le=10_000)
    # Most shared labels one person can add to their library from the catalogue.
    library_shared_limit: int = Field(default=50, ge=1, le=10_000)
    # Labels added from the catalogue per person per hour (own allowance, so adds never block uploads).
    library_adds_per_hour: int = Field(default=60, ge=1, le=10_000)
    # GET /api/documents per person per minute; the library polls it every 2 s while a document is read.
    documents_list_per_minute: int = Field(default=60, ge=1, le=10_000)
    # Reads per person per minute, one shared allowance: the conversation list (with or without q), one
    # conversation, one document and the catalogue. The 2 s document list poll keeps its own allowance.
    reads_per_minute: int = Field(default=120, ge=1, le=10_000)
    chunks_per_document: int = Field(default=2000, ge=10, le=100_000)

    user_session_hours: int = 2  # same as admins (Jude, 2026-12-12)
    admin_session_hours: int = 2

    # Cloudflare R2 (S3 compatible) for original uploads. Unset locally until Jude adds a bucket token;
    # uploads then answer 503 rather than the app failing to start.
    r2_account_id: str | None = None
    r2_access_key_id: SecretStr | None = None
    r2_secret_access_key: SecretStr | None = None
    r2_bucket: str | None = None

    # Embeddings (Voyage). Without a key, uploads are stored but marked failed with a clear message.
    voyage_api_key: SecretStr | None = None
    embed_model: str = "voyage-4"
    # Price per million embedded tokens, for the rebuild index cost estimate in netops.
    embed_usd_per_million_tokens: float = Field(default=0.06, ge=0, le=1000)
    # Retrieval relevance floor: the best vector match must reach this cosine similarity, or the keyword
    # leg must match, or Cradle refuses without calling the model. Provisional; tuned on the eval set (2.8).
    # Tuned on the eval set (2026-12-12, voyage-4): real questions bottom out at 0.565, unrelated ones top out
    # at 0.447 (a drug none of the labels cover). 0.50 sits in the gap.
    retrieval_min_similarity: float = Field(default=0.50, ge=0, le=1)
    # A keyword match must also reach this similarity to count (Janus finding 5): a passage that only shares
    # words with the question cannot ride along. Eval set (2026-12-13, voyage-4): keyword hits that answer
    # the question score 0.53 or more at the top of each question, unrelated questions have no keyword hit
    # and reach at most 0.447 by meaning. 0.45 sits above that and keeps hit rate and in scope recall at 1.00
    # (MRR 0.809; 0.835 at 0.30 and 0.40), PR 11 review S4.
    retrieval_keyword_min_similarity: float = Field(default=0.45, ge=0, le=1)
    # Answering (Claude). Opus writes answers; Sonnet rewrites follow ups into standalone search queries.
    anthropic_api_key: SecretStr | None = None
    answer_model: str = "claude-opus-5-5"
    rewrite_model: str = "claude-sonnet-5-5"
    # External check (4.6b): a separate call with the Claude web search tool, only on the person's request.
    external_check_model: str = "claude-opus-5-5"
    # External checks per person per UTC day.
    external_check_daily_limit: int = Field(default=10, ge=1, le=200)
    # Web searches one check may run.
    external_check_max_searches: int = Field(default=3, ge=1, le=10)
    # OpenAI: moderation (2.5), the eval judge, and the comparison embedding adapter.
    openai_api_key: SecretStr | None = None
    # Answer quality (4.5). The independent judge model on OpenAI; no default, so evaluations cannot run
    # until it is set. Its prices per million tokens are set beside it (never guessed here).
    # Both prices must be above 0 before a run may start, so the spend guard sees judge cost.
    eval_judge_model: str | None = None
    eval_judge_usd_per_million_input: float = Field(default=0.0, ge=0, le=1000)
    eval_judge_usd_per_million_output: float = Field(default=0.0, ge=0, le=1000)
    # A run stops once answers plus judging have cost more than this.
    eval_max_cost_usd: float = Field(default=3.00, gt=0, le=100)
    # A run passes only when every one of these holds.
    eval_target_faithful: float = Field(default=0.90, ge=0, le=1)
    eval_target_relevant: float = Field(default=0.85, ge=0, le=1)
    eval_target_citations_correct: float = Field(default=0.90, ge=0, le=1)
    eval_target_refusals_correct: float = Field(default=0.95, ge=0, le=1)
    # Share of in scope questions answered (not refused), so a run that refuses most of them cannot pass.
    eval_target_answered_in_scope: float = Field(default=0.90, ge=0, le=1)

    upload_max_bytes: int = Field(default=20 * 1024 * 1024, ge=1)
    upload_max_pages: int = Field(default=300, ge=1)

    @field_validator("admin_emails", mode="before")
    @classmethod
    def _split_emails(cls, value: object) -> frozenset[str]:
        if isinstance(value, str):
            return frozenset(e.strip().lower() for e in value.split(",") if e.strip())
        if isinstance(value, (set, frozenset, list, tuple)):
            return frozenset(str(e).strip().lower() for e in value)
        raise ValueError("ADMIN_EMAILS must be a comma separated list")

    @field_validator("app_host", "admin_host")
    @classmethod
    def _bare_host(cls, value: str) -> str:
        value = value.strip().lower()
        if "/" in value or not value:
            raise ValueError("host must be a bare hostname, optionally with a port")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
