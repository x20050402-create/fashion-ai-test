from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class GenerationImageInput:
    filename: str
    content_type: str
    data: bytes


@dataclass(frozen=True)
class GenerationRequest:
    front_image: GenerationImageInput
    back_image: GenerationImageInput | None = None


@dataclass(frozen=True)
class GenerationResult:
    success: bool
    images: list[str]
    marketing: dict[str, Any]
    usage: dict[str, Any]
    provider_metadata: dict[str, Any] = field(default_factory=dict)
    compatibility_fields: dict[str, Any] = field(default_factory=dict)

    def to_api_response(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "images": list(self.images),
            "marketing": dict(self.marketing),
            "usage": dict(self.usage),
            **dict(self.compatibility_fields),
        }

