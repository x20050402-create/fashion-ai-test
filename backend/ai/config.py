import os


DEFAULT_GENERATION_PROVIDER = "coze"


def get_generation_provider_name() -> str:
    return os.getenv("AI_GENERATION_PROVIDER", DEFAULT_GENERATION_PROVIDER).strip().lower()

