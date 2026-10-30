from .config import get_generation_provider_name
from .providers.base import GenerationProvider
from .providers.coze import CozeProvider
from .schemas import GenerationRequest, GenerationResult


def create_generation_provider() -> GenerationProvider:
    provider_name = get_generation_provider_name()
    if provider_name == "coze":
        return CozeProvider()
    if provider_name in {"seedream_test", "seedream"}:
        from .providers.direct_generation import DirectGenerationProvider
        return DirectGenerationProvider()
    raise ValueError(f"Unsupported AI generation provider: {provider_name}")


class AIOrchestrator:
    def __init__(self, provider: GenerationProvider | None = None) -> None:
        self.provider = provider or create_generation_provider()

    async def generate_product_assets(self, request: GenerationRequest) -> GenerationResult:
        return await self.provider.generate_product_assets(request)

