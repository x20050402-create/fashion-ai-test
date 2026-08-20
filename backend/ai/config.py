import os


DEFAULT_GENERATION_PROVIDER = "coze"
DEFAULT_VISION_PROVIDER = "coze"
DEFAULT_MARKETING_PROVIDER = "coze"
DEFAULT_GEMINI_VISION_MODEL = "gemini-3.5-flash"
DEFAULT_GEMINI_VISION_TIMEOUT_SECONDS = 120
DEFAULT_QWEN_MARKETING_MODEL = "qwen3.7-flash"
DEFAULT_QWEN_MARKETING_TIMEOUT_SECONDS = 60


def get_generation_provider_name() -> str:
    return os.getenv("AI_GENERATION_PROVIDER", DEFAULT_GENERATION_PROVIDER).strip().lower()


def get_vision_provider_name() -> str:
    return os.getenv("VISION_PROVIDER", DEFAULT_VISION_PROVIDER).strip().lower()


def get_marketing_provider_name() -> str:
    return os.getenv("MARKETING_PROVIDER", DEFAULT_MARKETING_PROVIDER).strip().lower()


def get_gemini_api_key() -> str:
    return os.getenv("GEMINI_API_KEY", "").strip()


def get_gemini_vision_model_name() -> str:
    return os.getenv("GEMINI_VISION_MODEL", DEFAULT_GEMINI_VISION_MODEL).strip()


def get_gemini_vision_timeout_seconds() -> float:
    raw_value = os.getenv("GEMINI_VISION_TIMEOUT_SECONDS", "").strip()
    if not raw_value:
        return float(DEFAULT_GEMINI_VISION_TIMEOUT_SECONDS)
    try:
        return max(float(raw_value), 1.0)
    except ValueError:
        return float(DEFAULT_GEMINI_VISION_TIMEOUT_SECONDS)


def get_gemini_http_proxy() -> str:
    return os.getenv("GEMINI_HTTP_PROXY", "").strip()


def get_dashscope_api_key() -> str:
    return os.getenv("DASHSCOPE_API_KEY", "").strip()


def get_dashscope_base_url() -> str:
    return os.getenv("DASHSCOPE_BASE_URL", "").strip()


def get_qwen_marketing_model_name() -> str:
    return os.getenv("QWEN_MARKETING_MODEL", DEFAULT_QWEN_MARKETING_MODEL).strip()


def get_qwen_marketing_timeout_seconds() -> float:
    raw_value = os.getenv("QWEN_MARKETING_TIMEOUT_SECONDS", "").strip()
    if not raw_value:
        return float(DEFAULT_QWEN_MARKETING_TIMEOUT_SECONDS)
    try:
        return max(float(raw_value), 1.0)
    except ValueError:
        return float(DEFAULT_QWEN_MARKETING_TIMEOUT_SECONDS)
