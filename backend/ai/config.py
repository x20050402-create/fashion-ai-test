import os


DEFAULT_GENERATION_PROVIDER = "coze"
DEFAULT_VISION_PROVIDER = "coze"
DEFAULT_GEMINI_VISION_MODEL = "gemini-3.5-flash"
DEFAULT_GEMINI_VISION_TIMEOUT_SECONDS = 120


def get_generation_provider_name() -> str:
    return os.getenv("AI_GENERATION_PROVIDER", DEFAULT_GENERATION_PROVIDER).strip().lower()


def get_vision_provider_name() -> str:
    return os.getenv("VISION_PROVIDER", DEFAULT_VISION_PROVIDER).strip().lower()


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
