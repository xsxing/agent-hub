"""框架环境配置：默认值、布尔/整数解析与非法值 fail fast。"""

import pytest
from agent_runtime.framework.config import ConfigError, Settings


def _clear(monkeypatch):
    for name in (
        "AGENT_WORKSPACE_ROOT",
        "AGENT_WORKSPACE_TOOLS_ENABLED",
        "AGENT_RETENTION_DAYS",
        "AGENT_MAX_FILE_BYTES",
        "AGENT_MAX_WORKSPACE_BYTES",
        "AGENT_MAX_WORKSPACE_FILES",
        "AGENT_FILE_REF_MAX_FILES",
        "AGENT_FILE_REF_MAX_BYTES",
        "AGENT_FILE_REF_TOTAL_BYTES",
        "AGENT_SESSION_REF_MAX_SESSIONS",
        "AGENT_SESSION_REF_MAX_MESSAGES",
        "AGENT_SESSION_REF_MAX_CHARS",
        "AGENT_SESSION_REF_TOTAL_CHARS",
        "AGENT_ASSET_SIGNING_KEY",
        "AGENT_ASSET_URL_TTL",
        "AGENT_IMAGE_MAX_BYTES",
        "AGENT_ASSET_MAX_COUNT",
        "AGENT_ASSET_MAX_BYTES",
        "AGENT_TERMINAL_TIMEOUT",
        "AGENT_TERMINAL_OUTPUT_LIMIT",
        "AGENT_TOOL_CACHE_TTL",
        "AGENT_MAX_DELEGATE_DEPTH",
        "AGENT_MAX_TOTAL_LLM_CALLS",
        "AGENT_MAX_HANDOFFS",
        "AGENT_KB_MAX_DOCUMENT_BYTES",
        "AGENT_KB_MAX_CHUNKS",
        "AGENT_KB_PDF_MAX_PAGES",
        "AGENT_KB_SHEET_MAX_ROWS",
        "AGENT_KB_SHEET_MAX_COLS",
        "AGENT_KB_MAX_SHEETS",
        "AGENT_KB_DOCX_MAX_BLOCKS",
        "AGENT_KB_SEARCH_TOP_K",
        "AGENT_KB_SEARCH_MIN_SCORE",
        "AGENT_KB_HYBRID_ENABLED",
        "AGENT_KB_HYBRID_CANDIDATES",
        "AGENT_KB_RRF_K",
        "AGENT_KB_QUERY_TOP_TOKENS",
        "AGENT_KB_MAX_CHUNKS_PER_DOCUMENT",
        "AGENT_KB_MAX_CHUNKS_PER_HEADING",
        "AGENT_KB_EXHAUSTIVE_RERANK_MAX_CHUNKS",
        "AGENT_RERANK_PROVIDER",
        "AGENT_RERANK_BASE_URL",
        "AGENT_RERANK_MODEL",
        "AGENT_RERANK_TIMEOUT",
        "AGENT_RERANK_MIN_SCORE",
        "AGENT_KB_BATCH_MAX_FILES",
        "AGENT_KB_BATCH_MAX_BYTES",
        "AGENT_KB_WORKER_POLL_SECONDS",
        "AGENT_KB_JOB_STALE_SECONDS",
        "AGENT_SESSION_TITLE_ENABLED",
        "AGENT_SESSION_TITLE_MAX_CHARS",
        "AGENT_SESSION_TITLE_TIMEOUT",
        "AGENT_TOPIC_SUGGESTIONS_ENABLED",
        "AGENT_TOPIC_SUGGESTIONS_TIMEOUT",
        "AGENT_TOPIC_SUGGESTIONS_MAX",
        "AGENT_WEB_SEARCH_ENABLED",
        "AGENT_WEB_SEARCH_PROVIDER",
        "AGENT_WEB_SEARCH_DEEPSEEK_API_KEY",
        "AGENT_WEB_SEARCH_DEEPSEEK_BASE_URL",
        "AGENT_WEB_SEARCH_TAVILY_API_KEY",
        "AGENT_WEB_SEARCH_TAVILY_BASE_URL",
        "TAVILY_API_KEY",
        "AGENT_WEB_SEARCH_TIMEOUT",
        "AGENT_WEB_SEARCH_COUNT",
        "AGENT_WEB_SEARCH_MAX_COUNT",
        "AGENT_WEB_FETCH_MAX_CHARS",
        "AGENT_PROMPT_SECURITY_ENABLED",
        "AGENT_PROMPT_SECURITY_APPROVAL_FLOOR",
        "AGENT_APPROVAL_DETAIL_MAX_CHARS",
        "AGENT_SINK_POLICY_ENABLED",
        "AGENT_SINK_POLICY_ALLOWED_DOMAINS",
        "AGENT_SINK_POLICY_DENIED_DOMAINS",
        "AGENT_SINK_POLICY_SEARCH_MAX_QUERY_CHARS",
        "AGENT_OUTPUT_SAFETY_ENABLED",
        "AGENT_OUTPUT_MODERATION_ENABLED",
        "AGENT_OUTPUT_MODERATION_ACTION",
        "AGENT_OUTPUT_BLOCKLIST_TERMS",
        "AGENT_OUTPUT_BLOCKLIST_PATTERNS",
        "AGENT_OUTPUT_MAX_CHARS",
        "AGENT_OUTPUT_MODERATION_ENDPOINT",
        "AGENT_OUTPUT_MODERATION_API_KEY",
        "AGENT_OUTPUT_MODERATION_TIMEOUT",
        "AGENT_OUTPUT_MODERATION_FAILURE_MODE",
        "AGENT_OUTPUT_REDACTION_ENABLED",
        "AGENT_OUTPUT_REDACTION_CATEGORIES",
        "AGENT_OUTPUT_REDACT_TOOL_OBSERVATIONS",
        "AGENT_CITATIONS_MODE",
        "AGENT_CITATIONS_REQUIRE_FOR_TOOLS",
        "AGENT_CITATIONS_RETRIES",
    ):
        monkeypatch.delenv(name, raising=False)


def test_defaults(monkeypatch):
    _clear(monkeypatch)
    settings = Settings.from_env()
    assert settings.workspace_root == "/tmp/agent-hub-workspaces"
    assert settings.workspace_tools_enabled is False
    assert settings.retention_days == 30
    assert settings.max_file_bytes == 1024 * 1024
    assert settings.max_workspace_bytes == 20 * 1024 * 1024
    assert settings.max_workspace_files == 1000
    assert settings.session_ref_max_sessions == 3
    assert settings.session_ref_max_messages == 12
    assert settings.session_ref_max_chars == 4000
    assert settings.session_ref_total_chars == 8000
    assert settings.asset_url_ttl == 600
    assert settings.image_max_bytes == 5 * 1024 * 1024
    assert settings.asset_max_count == 50
    assert settings.asset_max_bytes == 50 * 1024 * 1024
    assert settings.terminal_timeout == 30
    assert settings.terminal_output_limit == 64 * 1024
    assert settings.tool_cache_ttl == 60
    assert settings.max_delegate_depth == 2
    assert settings.max_total_llm_calls == 32
    assert settings.max_handoffs == 3
    assert settings.kb_max_document_bytes == 20 * 1024 * 1024
    assert settings.kb_max_chunks == 5000
    assert settings.kb_pdf_max_pages == 500
    assert settings.kb_sheet_max_rows == 2000
    assert settings.kb_sheet_max_cols == 50
    assert settings.kb_max_sheets == 50
    assert settings.kb_docx_max_blocks == 20000
    assert settings.kb_hybrid_enabled is True
    assert settings.kb_hybrid_candidates == 20
    assert settings.kb_rrf_k == 60
    assert settings.kb_query_top_tokens == 32
    assert settings.kb_max_chunks_per_document == 3
    assert settings.kb_max_chunks_per_heading == 2
    assert settings.kb_exhaustive_rerank_max_chunks == 0
    assert settings.rerank_provider == "tei"
    assert settings.rerank_base_url == ""
    assert settings.rerank_model == "BAAI/bge-reranker-v2-m3"
    assert settings.rerank_timeout == 15
    assert settings.rerank_min_score == 0.0
    assert settings.kb_batch_max_files == 10
    assert settings.kb_batch_max_bytes == 20 * 1024 * 1024
    assert settings.kb_worker_poll_seconds == 2
    assert settings.kb_job_stale_seconds == 1800
    assert settings.session_title_enabled is True
    assert settings.session_title_max_chars == 30
    assert settings.session_title_timeout == 10
    assert settings.topic_suggestions_enabled is True
    assert settings.topic_suggestions_timeout == 5
    assert settings.topic_suggestions_max == 3
    assert settings.web_search_enabled is True
    assert settings.web_search_provider == "auto"
    assert settings.web_search_deepseek_api_key == ""
    assert settings.web_search_deepseek_base_url == "https://api.deepseek.com"
    assert settings.web_search_tavily_api_key == ""
    assert settings.web_search_tavily_base_url == "https://api.tavily.com"
    assert settings.web_search_timeout == 15
    assert settings.web_search_count == 5
    assert settings.web_search_max_count == 10
    assert settings.web_fetch_max_chars == 12000
    assert settings.prompt_security_enabled is True
    assert settings.prompt_security_approval_floor is True
    assert settings.approval_detail_max_chars == 8192
    assert settings.sink_policy_enabled is True
    assert settings.sink_policy_allowed_domains == ()
    assert settings.sink_policy_denied_domains == ()
    assert settings.sink_policy_search_max_query_chars == 2048


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("1", True),
        ("true", True),
        ("TRUE", True),
        ("yes", True),
        ("on", True),
        ("0", False),
        ("false", False),
        ("no", False),
        ("off", False),
    ],
)
def test_boolean_parsing(monkeypatch, raw, expected):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_WORKSPACE_TOOLS_ENABLED", raw)
    assert Settings.from_env().workspace_tools_enabled is expected


def test_invalid_boolean(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_WORKSPACE_TOOLS_ENABLED", "maybe")
    with pytest.raises(ConfigError, match="AGENT_WORKSPACE_TOOLS_ENABLED"):
        Settings.from_env()


def test_invalid_integer(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_RETENTION_DAYS", "thirty")
    with pytest.raises(ConfigError, match="AGENT_RETENTION_DAYS"):
        Settings.from_env()


def test_non_positive_integer(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_TERMINAL_TIMEOUT", "0")
    with pytest.raises(ConfigError, match="AGENT_TERMINAL_TIMEOUT"):
        Settings.from_env()


def test_custom_values(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", "/data/ws")
    monkeypatch.setenv("AGENT_WORKSPACE_TOOLS_ENABLED", "true")
    monkeypatch.setenv("AGENT_RETENTION_DAYS", "7")
    monkeypatch.setenv("AGENT_MAX_TOTAL_LLM_CALLS", "64")
    settings = Settings.from_env()
    assert settings.workspace_root == "/data/ws"
    assert settings.workspace_tools_enabled is True
    assert settings.retention_days == 7
    assert settings.max_total_llm_calls == 64


def test_kb_format_limits_from_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_KB_MAX_DOCUMENT_BYTES", "123456")
    monkeypatch.setenv("AGENT_KB_MAX_CHUNKS", "7")
    monkeypatch.setenv("AGENT_KB_PDF_MAX_PAGES", "9")
    monkeypatch.setenv("AGENT_KB_SHEET_MAX_ROWS", "11")
    monkeypatch.setenv("AGENT_KB_SHEET_MAX_COLS", "13")
    monkeypatch.setenv("AGENT_KB_MAX_SHEETS", "15")
    monkeypatch.setenv("AGENT_KB_DOCX_MAX_BLOCKS", "17")
    monkeypatch.setenv("AGENT_KB_BATCH_MAX_FILES", "2")
    monkeypatch.setenv("AGENT_KB_BATCH_MAX_BYTES", "2048")
    monkeypatch.setenv("AGENT_KB_WORKER_POLL_SECONDS", "7")
    monkeypatch.setenv("AGENT_KB_JOB_STALE_SECONDS", "19")
    settings = Settings.from_env()
    assert settings.kb_max_document_bytes == 123456
    assert settings.kb_max_chunks == 7
    assert settings.kb_pdf_max_pages == 9
    assert settings.kb_sheet_max_rows == 11
    assert settings.kb_sheet_max_cols == 13
    assert settings.kb_max_sheets == 15
    assert settings.kb_docx_max_blocks == 17
    assert settings.kb_batch_max_files == 2
    assert settings.kb_batch_max_bytes == 2048
    assert settings.kb_worker_poll_seconds == 7
    assert settings.kb_job_stale_seconds == 19


def test_invalid_kb_format_limit(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_KB_PDF_MAX_PAGES", "0")
    with pytest.raises(ConfigError, match="AGENT_KB_PDF_MAX_PAGES"):
        Settings.from_env()


def test_session_title_settings_from_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_SESSION_TITLE_ENABLED", "false")
    monkeypatch.setenv("AGENT_SESSION_TITLE_MAX_CHARS", "42")
    monkeypatch.setenv("AGENT_SESSION_TITLE_TIMEOUT", "3")
    settings = Settings.from_env()
    assert settings.session_title_enabled is False
    assert settings.session_title_max_chars == 42
    assert settings.session_title_timeout == 3


@pytest.mark.parametrize("name", ["AGENT_SESSION_TITLE_MAX_CHARS", "AGENT_SESSION_TITLE_TIMEOUT"])
def test_session_title_limits_must_be_positive(monkeypatch, name):
    _clear(monkeypatch)
    monkeypatch.setenv(name, "0")
    with pytest.raises(ConfigError, match=name):
        Settings.from_env()


def test_invalid_session_title_boolean(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_SESSION_TITLE_ENABLED", "maybe")
    with pytest.raises(ConfigError, match="AGENT_SESSION_TITLE_ENABLED"):
        Settings.from_env()


def test_topic_suggestion_settings_from_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_TOPIC_SUGGESTIONS_ENABLED", "false")
    monkeypatch.setenv("AGENT_TOPIC_SUGGESTIONS_TIMEOUT", "9")
    monkeypatch.setenv("AGENT_TOPIC_SUGGESTIONS_MAX", "2")
    settings = Settings.from_env()
    assert settings.topic_suggestions_enabled is False
    assert settings.topic_suggestions_timeout == 9
    assert settings.topic_suggestions_max == 2


@pytest.mark.parametrize("name", ["AGENT_TOPIC_SUGGESTIONS_TIMEOUT", "AGENT_TOPIC_SUGGESTIONS_MAX"])
def test_topic_suggestion_limits_must_be_positive(monkeypatch, name):
    _clear(monkeypatch)
    monkeypatch.setenv(name, "0")
    with pytest.raises(ConfigError, match=name):
        Settings.from_env()


def test_invalid_topic_suggestion_boolean(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_TOPIC_SUGGESTIONS_ENABLED", "maybe")
    with pytest.raises(ConfigError, match="AGENT_TOPIC_SUGGESTIONS_ENABLED"):
        Settings.from_env()


def test_blank_values_fall_back_to_defaults(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", "   ")
    monkeypatch.setenv("AGENT_RETENTION_DAYS", "  ")
    settings = Settings.from_env()
    assert settings.workspace_root == "/tmp/agent-hub-workspaces"
    assert settings.retention_days == 30


def test_session_ref_settings_from_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_SESSION_REF_MAX_SESSIONS", "5")
    monkeypatch.setenv("AGENT_SESSION_REF_MAX_MESSAGES", "20")
    monkeypatch.setenv("AGENT_SESSION_REF_MAX_CHARS", "1234")
    monkeypatch.setenv("AGENT_SESSION_REF_TOTAL_CHARS", "5678")
    settings = Settings.from_env()
    assert settings.session_ref_max_sessions == 5
    assert settings.session_ref_max_messages == 20
    assert settings.session_ref_max_chars == 1234
    assert settings.session_ref_total_chars == 5678


@pytest.mark.parametrize(
    "name",
    [
        "AGENT_SESSION_REF_MAX_SESSIONS",
        "AGENT_SESSION_REF_MAX_MESSAGES",
        "AGENT_SESSION_REF_MAX_CHARS",
        "AGENT_SESSION_REF_TOTAL_CHARS",
    ],
)
def test_session_ref_limits_must_be_positive_integers(monkeypatch, name):
    _clear(monkeypatch)
    monkeypatch.setenv(name, "0")
    with pytest.raises(ConfigError, match=name):
        Settings.from_env()

    monkeypatch.setenv(name, "not-a-number")
    with pytest.raises(ConfigError, match=name):
        Settings.from_env()


def test_asset_url_ttl_upper_bound(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_ASSET_URL_TTL", "3601")
    with pytest.raises(ConfigError, match="AGENT_ASSET_URL_TTL"):
        Settings.from_env()

    monkeypatch.setenv("AGENT_ASSET_URL_TTL", "3600")
    assert Settings.from_env().asset_url_ttl == 3600


@pytest.mark.parametrize(
    "name",
    [
        "AGENT_ASSET_URL_TTL",
        "AGENT_IMAGE_MAX_BYTES",
        "AGENT_ASSET_MAX_COUNT",
        "AGENT_ASSET_MAX_BYTES",
    ],
)
def test_asset_limits_must_be_positive(monkeypatch, name):
    _clear(monkeypatch)
    monkeypatch.setenv(name, "0")
    with pytest.raises(ConfigError, match=name):
        Settings.from_env()


def test_web_search_settings_from_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_WEB_SEARCH_ENABLED", "false")
    monkeypatch.setenv("AGENT_WEB_SEARCH_PROVIDER", "Tavily")
    monkeypatch.setenv("AGENT_WEB_SEARCH_DEEPSEEK_API_KEY", "ds-key")
    monkeypatch.setenv("AGENT_WEB_SEARCH_DEEPSEEK_BASE_URL", "https://ds.example/")
    monkeypatch.setenv("AGENT_WEB_SEARCH_TAVILY_API_KEY", "tvly-key")
    monkeypatch.setenv("AGENT_WEB_SEARCH_TAVILY_BASE_URL", "https://tvly.example/")
    monkeypatch.setenv("AGENT_WEB_SEARCH_TIMEOUT", "9")
    monkeypatch.setenv("AGENT_WEB_SEARCH_COUNT", "3")
    monkeypatch.setenv("AGENT_WEB_SEARCH_MAX_COUNT", "7")
    monkeypatch.setenv("AGENT_WEB_FETCH_MAX_CHARS", "2048")
    settings = Settings.from_env()
    assert settings.web_search_enabled is False
    assert settings.web_search_provider == "tavily"
    assert settings.web_search_deepseek_api_key == "ds-key"
    assert settings.web_search_deepseek_base_url == "https://ds.example"
    assert settings.web_search_tavily_api_key == "tvly-key"
    assert settings.web_search_tavily_base_url == "https://tvly.example"
    assert settings.web_search_timeout == 9
    assert settings.web_search_count == 3
    assert settings.web_search_max_count == 7
    assert settings.web_fetch_max_chars == 2048


def test_web_search_tavily_key_falls_back_to_generic_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("TAVILY_API_KEY", "generic-tvly")
    assert Settings.from_env().web_search_tavily_api_key == "generic-tvly"

    monkeypatch.setenv("AGENT_WEB_SEARCH_TAVILY_API_KEY", "prefixed-tvly")
    assert Settings.from_env().web_search_tavily_api_key == "prefixed-tvly"


def test_invalid_web_search_provider(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_WEB_SEARCH_PROVIDER", "bing")
    with pytest.raises(ConfigError, match="AGENT_WEB_SEARCH_PROVIDER"):
        Settings.from_env()


def test_web_search_count_cannot_exceed_max(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_WEB_SEARCH_COUNT", "11")
    monkeypatch.setenv("AGENT_WEB_SEARCH_MAX_COUNT", "10")
    with pytest.raises(ConfigError, match="AGENT_WEB_SEARCH_COUNT"):
        Settings.from_env()


@pytest.mark.parametrize(
    "name",
    [
        "AGENT_WEB_SEARCH_TIMEOUT",
        "AGENT_WEB_SEARCH_COUNT",
        "AGENT_WEB_SEARCH_MAX_COUNT",
        "AGENT_WEB_FETCH_MAX_CHARS",
    ],
)
def test_web_search_limits_must_be_positive(monkeypatch, name):
    _clear(monkeypatch)
    monkeypatch.setenv(name, "0")
    with pytest.raises(ConfigError, match=name):
        Settings.from_env()


def test_web_search_count_upper_bounds(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_WEB_SEARCH_COUNT", "11")
    monkeypatch.setenv("AGENT_WEB_SEARCH_MAX_COUNT", "10")
    with pytest.raises(ConfigError, match="AGENT_WEB_SEARCH_COUNT"):
        Settings.from_env()

    monkeypatch.setenv("AGENT_WEB_SEARCH_COUNT", "10")
    assert Settings.from_env().web_search_count == 10


def test_kb_hybrid_settings_from_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_KB_HYBRID_ENABLED", "false")
    monkeypatch.setenv("AGENT_KB_HYBRID_CANDIDATES", "50")
    monkeypatch.setenv("AGENT_KB_RRF_K", "30")
    monkeypatch.setenv("AGENT_KB_QUERY_TOP_TOKENS", "16")
    monkeypatch.setenv("AGENT_KB_MAX_CHUNKS_PER_DOCUMENT", "0")
    monkeypatch.setenv("AGENT_KB_MAX_CHUNKS_PER_HEADING", "1")
    monkeypatch.setenv("AGENT_KB_EXHAUSTIVE_RERANK_MAX_CHUNKS", "200")
    monkeypatch.setenv("AGENT_RERANK_PROVIDER", "infinity")
    monkeypatch.setenv("AGENT_RERANK_BASE_URL", "http://infinity:7997")
    monkeypatch.setenv("AGENT_RERANK_MODEL", "custom/model")
    monkeypatch.setenv("AGENT_RERANK_TIMEOUT", "5")
    monkeypatch.setenv("AGENT_RERANK_MIN_SCORE", "0.35")
    settings = Settings.from_env()
    assert settings.kb_hybrid_enabled is False
    assert settings.kb_hybrid_candidates == 50
    assert settings.kb_rrf_k == 30
    assert settings.kb_query_top_tokens == 16
    assert settings.kb_max_chunks_per_document == 0
    assert settings.kb_max_chunks_per_heading == 1
    assert settings.kb_exhaustive_rerank_max_chunks == 200
    assert settings.rerank_provider == "infinity"
    assert settings.rerank_base_url == "http://infinity:7997"
    assert settings.rerank_model == "custom/model"
    assert settings.rerank_timeout == 5
    assert settings.rerank_min_score == 0.35


@pytest.mark.parametrize(
    "name, value",
    [
        ("AGENT_KB_HYBRID_CANDIDATES", "0"),
        ("AGENT_KB_HYBRID_CANDIDATES", "101"),
        ("AGENT_KB_RRF_K", "0"),
        ("AGENT_KB_QUERY_TOP_TOKENS", "0"),
        ("AGENT_KB_QUERY_TOP_TOKENS", "65"),
        ("AGENT_KB_MAX_CHUNKS_PER_DOCUMENT", "-1"),
        ("AGENT_KB_MAX_CHUNKS_PER_HEADING", "-1"),
        ("AGENT_KB_EXHAUSTIVE_RERANK_MAX_CHUNKS", "-1"),
        ("AGENT_RERANK_TIMEOUT", "0"),
        ("AGENT_RERANK_MIN_SCORE", "-0.1"),
        ("AGENT_RERANK_MIN_SCORE", "1.1"),
    ],
)
def test_kb_hybrid_settings_reject_out_of_range(monkeypatch, name, value):
    _clear(monkeypatch)
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        Settings.from_env()


def test_kb_hybrid_settings_upper_bounds(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_KB_HYBRID_CANDIDATES", "100")
    monkeypatch.setenv("AGENT_KB_QUERY_TOP_TOKENS", "64")
    monkeypatch.setenv("AGENT_RERANK_MIN_SCORE", "1.0")
    settings = Settings.from_env()
    assert settings.kb_hybrid_candidates == 100
    assert settings.kb_query_top_tokens == 64
    assert settings.rerank_min_score == 1.0


def test_invalid_rerank_provider(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_RERANK_PROVIDER", "cohere")
    with pytest.raises(ConfigError, match="AGENT_RERANK_PROVIDER"):
        Settings.from_env()


def test_invalid_kb_hybrid_boolean(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_KB_HYBRID_ENABLED", "maybe")
    with pytest.raises(ConfigError, match="AGENT_KB_HYBRID_ENABLED"):
        Settings.from_env()


def test_prompt_security_settings_from_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_PROMPT_SECURITY_ENABLED", "false")
    monkeypatch.setenv("AGENT_PROMPT_SECURITY_APPROVAL_FLOOR", "false")
    monkeypatch.setenv("AGENT_APPROVAL_DETAIL_MAX_CHARS", "4096")
    settings = Settings.from_env()
    assert settings.prompt_security_enabled is False
    assert settings.prompt_security_approval_floor is False
    assert settings.approval_detail_max_chars == 4096


def test_invalid_prompt_security_boolean(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_PROMPT_SECURITY_ENABLED", "maybe")
    with pytest.raises(ConfigError, match="AGENT_PROMPT_SECURITY_ENABLED"):
        Settings.from_env()


def test_approval_detail_max_chars_must_be_at_least_256(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_APPROVAL_DETAIL_MAX_CHARS", "255")
    with pytest.raises(ConfigError, match="AGENT_APPROVAL_DETAIL_MAX_CHARS"):
        Settings.from_env()


def test_sink_policy_settings_from_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_SINK_POLICY_ENABLED", "false")
    monkeypatch.setenv("AGENT_SINK_POLICY_ALLOWED_DOMAINS", "Example.com, api.example.com")
    monkeypatch.setenv("AGENT_SINK_POLICY_DENIED_DOMAINS", "evil.example")
    monkeypatch.setenv("AGENT_SINK_POLICY_SEARCH_MAX_QUERY_CHARS", "128")
    settings = Settings.from_env()
    assert settings.sink_policy_enabled is False
    assert settings.sink_policy_allowed_domains == ("example.com", "api.example.com")
    assert settings.sink_policy_denied_domains == ("evil.example",)
    assert settings.sink_policy_search_max_query_chars == 128


def test_invalid_sink_policy_boolean(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_SINK_POLICY_ENABLED", "maybe")
    with pytest.raises(ConfigError, match="AGENT_SINK_POLICY_ENABLED"):
        Settings.from_env()


def test_sink_policy_search_limit_must_be_at_least_64(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_SINK_POLICY_SEARCH_MAX_QUERY_CHARS", "63")
    with pytest.raises(ConfigError, match="AGENT_SINK_POLICY_SEARCH_MAX_QUERY_CHARS"):
        Settings.from_env()


def test_output_safety_and_citation_defaults(monkeypatch):
    _clear(monkeypatch)
    settings = Settings.from_env()
    assert settings.output_safety_enabled is True
    assert settings.output_moderation_enabled is True
    assert settings.output_moderation_action == "block"
    assert settings.output_blocklist_terms == ()
    assert settings.output_blocklist_patterns == ()
    assert settings.output_max_chars == 0
    assert settings.output_moderation_endpoint == ""
    assert settings.output_moderation_api_key == ""
    assert settings.output_moderation_timeout == 5.0
    assert settings.output_moderation_failure_mode == "open"
    assert settings.output_redaction_enabled is True
    assert settings.output_redaction_categories == (
        "api_key",
        "jwt",
        "password",
        "email",
        "phone",
        "cn_id",
        "credit_card",
    )
    assert settings.output_redact_tool_observations is False
    assert settings.citation_mode == "warn"
    assert settings.citation_require_for_tools is True
    assert settings.citation_retries == 1


def test_output_safety_and_citation_from_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_OUTPUT_SAFETY_ENABLED", "false")
    monkeypatch.setenv("AGENT_OUTPUT_MODERATION_ENABLED", "false")
    monkeypatch.setenv("AGENT_OUTPUT_MODERATION_ACTION", "redact")
    monkeypatch.setenv("AGENT_OUTPUT_BLOCKLIST_TERMS", "违禁词, BadWord")
    monkeypatch.setenv("AGENT_OUTPUT_BLOCKLIST_PATTERNS", r"secret-\d+\nfoo\s+bar")
    monkeypatch.setenv("AGENT_OUTPUT_MAX_CHARS", "100")
    monkeypatch.setenv("AGENT_OUTPUT_MODERATION_ENDPOINT", "https://mod.example/check")
    monkeypatch.setenv("AGENT_OUTPUT_MODERATION_API_KEY", "mod-key")
    monkeypatch.setenv("AGENT_OUTPUT_MODERATION_TIMEOUT", "2.5")
    monkeypatch.setenv("AGENT_OUTPUT_MODERATION_FAILURE_MODE", "closed")
    monkeypatch.setenv("AGENT_OUTPUT_REDACTION_ENABLED", "false")
    monkeypatch.setenv("AGENT_OUTPUT_REDACTION_CATEGORIES", "Email,Phone")
    monkeypatch.setenv("AGENT_OUTPUT_REDACT_TOOL_OBSERVATIONS", "true")
    monkeypatch.setenv("AGENT_CITATIONS_MODE", "STRICT")
    monkeypatch.setenv("AGENT_CITATIONS_REQUIRE_FOR_TOOLS", "false")
    monkeypatch.setenv("AGENT_CITATIONS_RETRIES", "2")
    settings = Settings.from_env()
    assert settings.output_safety_enabled is False
    assert settings.output_moderation_enabled is False
    assert settings.output_moderation_action == "redact"
    assert settings.output_blocklist_terms == ("违禁词", "BadWord")
    assert settings.output_blocklist_patterns == (r"secret-\d+", r"foo\s+bar")
    assert settings.output_max_chars == 100
    assert settings.output_moderation_endpoint == "https://mod.example/check"
    assert settings.output_moderation_api_key == "mod-key"
    assert settings.output_moderation_timeout == 2.5
    assert settings.output_moderation_failure_mode == "closed"
    assert settings.output_redaction_enabled is False
    assert settings.output_redaction_categories == ("email", "phone")
    assert settings.output_redact_tool_observations is True
    assert settings.citation_mode == "strict"
    assert settings.citation_require_for_tools is False
    assert settings.citation_retries == 2


def test_output_redaction_categories_none_disables_all(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("AGENT_OUTPUT_REDACTION_CATEGORIES", "none")
    assert Settings.from_env().output_redaction_categories == ()


@pytest.mark.parametrize(
    "name, value",
    [
        ("AGENT_OUTPUT_MODERATION_ACTION", "drop"),
        ("AGENT_OUTPUT_MODERATION_FAILURE_MODE", "retry"),
        ("AGENT_CITATIONS_MODE", "always"),
        ("AGENT_OUTPUT_MODERATION_ENDPOINT", "ftp://mod.example/check"),
        ("AGENT_OUTPUT_MODERATION_ENDPOINT", "not-a-url"),
        ("AGENT_OUTPUT_MODERATION_TIMEOUT", "0"),
        ("AGENT_OUTPUT_MAX_CHARS", "-1"),
        ("AGENT_OUTPUT_BLOCKLIST_PATTERNS", "("),
        ("AGENT_OUTPUT_REDACTION_CATEGORIES", "email,unknown"),
        ("AGENT_CITATIONS_RETRIES", "4"),
        ("AGENT_CITATIONS_RETRIES", "-1"),
    ],
)
def test_output_safety_and_citation_invalid_values(monkeypatch, name, value):
    _clear(monkeypatch)
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        Settings.from_env()
