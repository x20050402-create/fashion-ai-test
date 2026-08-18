from typing import Protocol

from ..schemas import GenerationRequest, GenerationResult


class GenerationProvider(Protocol):
    async def generate_product_assets(self, request: GenerationRequest) -> GenerationResult:
        ...

