from .providers.base import GenerationProvider
from .providers.direct_generation import DirectGenerationProvider
from .schemas import GenerationRequest, GenerationResult, BrandModeError


def create_generation_provider() -> DirectGenerationProvider:
    return DirectGenerationProvider()


class AIOrchestrator:
    def __init__(self, provider: GenerationProvider | None = None) -> None:
        self.provider = provider if provider is not None else create_generation_provider()

    async def generate_product_assets(self, request: GenerationRequest) -> GenerationResult:
        if not isinstance(self.provider, DirectGenerationProvider):
            raise BrandModeError('仅支持 V2 直连 Provider；不会切换服务商。')
        return await self.provider.generate_product_assets(request)
