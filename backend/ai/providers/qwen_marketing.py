import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..config import (
    get_dashscope_api_key,
    get_dashscope_base_url,
    get_qwen_marketing_model_name,
    get_qwen_marketing_timeout_seconds,
)
from ..schemas import (
    MARKETING_COPY_FIELDS,
    FashionAnalysis,
    MarketingCopy,
    MarketingCopySchemaError,
)
from .seedream import safe_identifier


QWEN_CHAT_COMPLETIONS_PATH = "/chat/completions"
QWEN_REQUEST_HEADERS = {"Content-Type": "application/json"}
MARKETING_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "marketing_copy",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "xiaohongshu_titles": {
                    "type": "array", "items": {"type": "string", "minLength": 1},
                    "minItems": 3, "maxItems": 3,
                },
                "xiaohongshu_content": {"type": "string", "minLength": 1},
                "wechat_copy": {"type": "string", "minLength": 1},
            },
            "required": list(MARKETING_COPY_FIELDS),
            "additionalProperties": False,
        },
    },
}

logger = logging.getLogger(__name__)


class QwenMarketingError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        error_type: str,
        http_status: int | None = None,
        raw_error: str = "",
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.http_status = http_status
        self.raw_error = raw_error


class QwenMarketingConfigError(QwenMarketingError):
    pass


class QwenMarketingRequestError(QwenMarketingError):
    pass


class QwenMarketingTimeoutError(QwenMarketingRequestError):
    pass


class MarketingCopyParseError(QwenMarketingError):
    pass


@dataclass(frozen=True)
class QwenMarketingCallDiagnostics:
    elapsed_seconds: float
    http_status: int | None
    json_parse_success: bool
    schema_valid: bool
    fields_present: dict[str, bool]
    raw_error_type: str
    model: str
    usage: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "elapsed_seconds": self.elapsed_seconds,
            "http_status": self.http_status,
            "json_parse_success": self.json_parse_success,
            "schema_valid": self.schema_valid,
            "fields_present": dict(self.fields_present),
            "raw_error_type": self.raw_error_type,
            "model": self.model,
            "usage": dict(self.usage) if isinstance(self.usage, dict) else None,
        }


@dataclass
class QwenMarketingProvider:
    api_key: str | None = None
    base_url: str | None = None
    model: str | None = None
    timeout_seconds: float | None = None
    http_client: httpx.AsyncClient | None = None
    last_diagnostics: QwenMarketingCallDiagnostics | None = field(default=None, init=False)

    async def generate_copy(self, fashion_analysis: FashionAnalysis) -> MarketingCopy:
        api_key = self._api_key()
        model = self._model()
        url = _chat_completions_url(self._base_url())
        body = self._build_request_body(fashion_analysis)
        started_at = time.perf_counter()

        try:
            if self.http_client is not None:
                response = await self.http_client.post(
                    url,
                    headers=_request_headers(api_key),
                    json=body,
                )
            else:
                async with httpx.AsyncClient(**self._http_client_kwargs()) as client:
                    response = await client.post(
                        url,
                        headers=_request_headers(api_key),
                        json=body,
                    )
        except httpx.TimeoutException as exc:
            elapsed = time.perf_counter() - started_at
            self._set_diagnostics(
                elapsed,
                http_status=None,
                json_parse_success=False,
                schema_valid=False,
                payload=None,
                usage=None,
                raw_error_type=type(exc).__name__,
            )
            raise QwenMarketingTimeoutError(
                "Qwen marketing request timed out.",
                error_type=type(exc).__name__,
                raw_error=str(exc),
            ) from exc
        except httpx.HTTPError as exc:
            elapsed = time.perf_counter() - started_at
            self._set_diagnostics(
                elapsed,
                http_status=None,
                json_parse_success=False,
                schema_valid=False,
                payload=None,
                usage=None,
                raw_error_type=type(exc).__name__,
            )
            raise QwenMarketingRequestError(
                "Qwen marketing request failed.",
                error_type=type(exc).__name__,
                raw_error=str(exc),
            ) from exc

        elapsed = time.perf_counter() - started_at
        http_status = response.status_code
        if response.status_code >= 400:
            self._set_diagnostics(
                elapsed,
                http_status=http_status,
                json_parse_success=False,
                schema_valid=False,
                payload=None,
                usage=None,
                raw_error_type="HTTPStatusError",
            )
            raise QwenMarketingRequestError(
                f"Qwen marketing API returned HTTP {response.status_code}.",
                error_type="HTTPStatusError",
                http_status=response.status_code,
                raw_error=response.text,
            )

        try:
            response_payload = response.json()
        except ValueError as exc:
            self._set_diagnostics(
                elapsed,
                http_status=http_status,
                json_parse_success=False,
                schema_valid=False,
                payload=None,
                usage=None,
                raw_error_type=type(exc).__name__,
            )
            raise MarketingCopyParseError(
                "Qwen marketing API returned invalid JSON response.",
                error_type=type(exc).__name__,
                http_status=http_status,
            ) from exc

        usage = response_payload.get("usage") if isinstance(response_payload, dict) else None
        try:
            raw_content = _extract_response_content(response_payload)
        except MarketingCopyParseError as exc:
            self._set_diagnostics(
                elapsed,
                http_status=http_status,
                json_parse_success=False,
                schema_valid=False,
                payload=None,
                usage=usage,
                raw_error_type=exc.error_type,
            )
            raise

        try:
            marketing_payload = json.loads(raw_content)
        except ValueError as exc:
            self._set_diagnostics(
                elapsed,
                http_status=http_status,
                json_parse_success=False,
                schema_valid=False,
                payload=None,
                usage=usage,
                raw_error_type=type(exc).__name__,
            )
            raise MarketingCopyParseError(
                "Qwen marketing response content was not valid JSON.",
                error_type=type(exc).__name__,
                http_status=http_status,
            ) from exc

        try:
            marketing_copy = MarketingCopy.from_dict(marketing_payload)
        except MarketingCopySchemaError as exc:
            self._set_diagnostics(
                elapsed,
                http_status=http_status,
                json_parse_success=True,
                schema_valid=False,
                payload=marketing_payload,
                usage=usage,
                raw_error_type=type(exc).__name__,
            )
            raise

        self._set_diagnostics(
            elapsed,
            http_status=http_status,
            json_parse_success=True,
            schema_valid=True,
            payload=marketing_payload,
            usage=usage,
            raw_error_type="",
        )
        logger.info(
            "Qwen marketing succeeded: marketing_provider=qwen model=%s elapsed=%.3f "
            "http_status=%s json_parse_success=%s schema_valid=%s fields_complete=%s",
            model,
            elapsed,
            http_status,
            True,
            True,
            True,
        )
        return marketing_copy

    def _api_key(self) -> str:
        api_key = (self.api_key if self.api_key is not None else get_dashscope_api_key()).strip()
        if not api_key:
            raise QwenMarketingConfigError(
                "DASHSCOPE_API_KEY is not configured.",
                error_type="MissingDashScopeApiKey",
            )
        return api_key

    def _base_url(self) -> str:
        base_url = (self.base_url if self.base_url is not None else get_dashscope_base_url()).strip()
        if not base_url:
            raise QwenMarketingConfigError(
                "DASHSCOPE_BASE_URL is not configured.",
                error_type="MissingDashScopeBaseUrl",
            )
        return base_url

    def _model(self) -> str:
        model = (self.model if self.model is not None else get_qwen_marketing_model_name()).strip()
        if not model:
            raise QwenMarketingConfigError(
                "QWEN_MARKETING_MODEL is not configured.",
                error_type="MissingQwenMarketingModel",
            )
        return model

    def _timeout_seconds(self) -> float:
        return self.timeout_seconds if self.timeout_seconds is not None else get_qwen_marketing_timeout_seconds()

    def _http_client_kwargs(self) -> dict[str, Any]:
        return {
            "timeout": httpx.Timeout(self._timeout_seconds()),
            "trust_env": False,
        }

    def _build_request_body(self, fashion_analysis: FashionAnalysis) -> dict[str, Any]:
        return {
            "model": self._model(),
            "messages": [
                {
                    "role": "system",
                    "content": _build_marketing_system_prompt(),
                },
                {
                    "role": "user",
                    "content": _build_marketing_user_prompt(fashion_analysis),
                },
            ],
            "temperature": 0.7,
            "enable_thinking": False,
            "response_format": MARKETING_RESPONSE_FORMAT,
        }

    def _set_diagnostics(
        self,
        elapsed_seconds: float,
        *,
        http_status: int | None,
        json_parse_success: bool,
        schema_valid: bool,
        payload: Any,
        usage: dict[str, Any] | None,
        raw_error_type: str,
    ) -> None:
        self.last_diagnostics = QwenMarketingCallDiagnostics(
            elapsed_seconds=elapsed_seconds,
            http_status=http_status,
            json_parse_success=json_parse_success,
            schema_valid=schema_valid,
            fields_present=_fields_present(payload),
            raw_error_type=raw_error_type,
            model=self._model(),
            usage=usage,
        )
        if not schema_valid:
            diagnostics = self.last_diagnostics
            # Field names are fixed by MarketingCopy; never log the response body or raw error.
            logger.warning(
                "Qwen marketing failed: model=%s error_type=%s http_status=%s json_parse_success=%s fields_present=%s",
                safe_identifier(diagnostics.model),
                safe_identifier(diagnostics.raw_error_type),
                diagnostics.http_status,
                diagnostics.json_parse_success,
                diagnostics.fields_present,
            )


def _request_headers(api_key: str) -> dict[str, str]:
    return {
        **QWEN_REQUEST_HEADERS,
        "Authorization": f"Bearer {api_key}",
    }


def _chat_completions_url(base_url: str) -> str:
    stripped = base_url.rstrip("/")
    if stripped.endswith(QWEN_CHAT_COMPLETIONS_PATH):
        return stripped
    return f"{stripped}{QWEN_CHAT_COMPLETIONS_PATH}"


def _extract_response_content(payload: dict[str, Any]) -> str:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise MarketingCopyParseError(
            "Qwen marketing response did not include choices.",
            error_type="MissingChoices",
        )

    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        raise MarketingCopyParseError(
            "Qwen marketing response choice was not an object.",
            error_type="InvalidChoice",
        )

    message = first_choice.get("message")
    if not isinstance(message, dict):
        raise MarketingCopyParseError(
            "Qwen marketing response choice did not include message.",
            error_type="MissingMessage",
        )

    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise MarketingCopyParseError(
            "Qwen marketing response message content was empty.",
            error_type="EmptyContent",
        )
    return content.strip()


def _fields_present(payload: Any) -> dict[str, bool]:
    if not isinstance(payload, dict):
        return {field_name: False for field_name in MARKETING_COPY_FIELDS}
    return {field_name: field_name in payload for field_name in MARKETING_COPY_FIELDS}


def _build_marketing_system_prompt() -> str:
    return (
        "你是女装电商营销文案师。你的任务是基于已经完成的 FashionAnalysis 生成中文营销文案。"
        "你必须只返回一个 JSON object，不要 Markdown，不要代码块，不要解释文字，不要开场白。"
        "JSON 必须且只能包含 xiaohongshu_titles、xiaohongshu_content、wechat_copy 三个字段。"
        "xiaohongshu_titles 必须是 3 条中文标题组成的数组，xiaohongshu_content 和 wechat_copy 必须是非空字符串。"
        "【事实边界最高优先级】营销转化能力永远不能凌驾于商品事实之上。"
        "只能使用 FashionAnalysis 中明确存在、可以合理确认的信息。"
        "严禁把视觉观察升级为真实物理属性、穿着体感、性能承诺或经营事实。"
        "在选择营销方向前，必须先根据 FashionAnalysis.product_type 和整体描述判断商品是单件商品，"
        "还是套装、两件套、上下装组合。只有输入明确属于套装或两件套时，才允许使用'套装'、"
        "'成套'、'上下装组合'、'一套'、'省去上下装搭配'、'成套搭配'、'两件套'等表达。"
        "如果 product_type 或 fashion_analysis 表明是毛衣、大衣、衬衫、上衣、裙子、裤子、外套、"
        "连衣裙、单件针织衫等单件商品，禁止写'这套'、'成套搭配'、'上下装组合'、"
        "'省去搭配上下装'、'成套感强'。单件商品应围绕轮廓、图案、配色、视觉质感、设计细节、"
        "风格、场景搭配可能性进行营销。"
        "fabric_visual_observation 只能用于描述视觉上看起来如何。允许写'视觉上呈现毛绒感'、"
        "'看起来有一定蓬松感'、'表面视觉纹理明显'、'视觉上有刷毛/毡感'、'看起来比较挺括'、"
        "'视觉上较平滑'。禁止把视觉观察改写为真实物理事实，例如'经过刷毛处理'、'采用某种工艺'、"
        "'触感柔软'、'摸起来柔软'、'穿起来舒适'、'保暖'、'温暖'、'亲肤'、'透气'、'不闷'、"
        "'有弹性'、'不束缚'、'无束缚感'、'不易变形'、'耐穿'、'抗皱'、'垂坠性好'，"
        "除非 FashionAnalysis 明确说明这是可确认事实而不是视觉推断。"
        "如果 FashionAnalysis 使用'视觉上'、'看起来'、'类似'、'呈现出'等推测措辞，"
        "营销文案必须继续保留这种不确定性，不能把'视觉上类似刷毛质感'改成'经过刷毛处理'。"
        "禁止直接生成'显瘦'、'显高'、'遮肉'、'修饰身材'、'显腿长'、'拉长腿部比例'、"
        "'对身材包容'、'谁穿都显瘦'、'高腰显瘦'、'高腰显高'，包括 #显瘦、#显高、#高腰显瘦、#遮肉。"
        "如果结构信息支持视觉比例描述，只能写'视觉上让比例更利落'、'腰线位置更明确'、"
        "'整体轮廓看起来更修长'、'视觉重心更高'、'线条看起来更干净'，不要升级为穿着效果保证。"
        "如果输入只说'视觉上较柔软'，可以写'视觉感觉柔和'，禁止写'柔软亲肤'、'穿着舒适'、"
        "'透气不闷'、'纯棉'、'高品质面料'。"
        "如果输入只说'视觉上较挺括'，可以写'线条看起来更利落'，禁止写'久穿不变形'、"
        "'抗皱'、'耐穿'、'中厚面料'。"
        "除非 FashionAnalysis 明确提供，否则绝对禁止生成新品、爆款、热卖、库存、现货、限量、销量、"
        "回购、顾客反馈、老客评价、店铺销售情况、价格、折扣、优惠、品牌、材质成分、产地、工艺、"
        "功能性参数、透气性、保暖性、耐久性、抗皱性、不易变形、亲肤、吸汗、显瘦效果保证、"
        "身材包容性保证。"
        "不要使用'很多顾客都在找'、'姐妹们反馈'、'卖得特别好'、'现货有限'、'新品到店'、"
        "'抓紧入手'等伪造社会证明或紧迫感的表达。"
        "允许做消费者价值转化，但必须从真实可见特征出发：例如高腰+A字轮廓只能写成"
        "'高腰与A字轮廓让整体比例看起来更利落'，不能写'任何身材穿都显瘦显高'；"
        "只有明确是套装或两件套时，才可以写'减少日常搭配时需要考虑的单品组合'，"
        "不能写'每天省下十分钟'。"
        "你需要在内部完成商品理解、商品定位、核心卖点提炼、差异化营销方向选择，但不要输出这些过程，"
        "不要输出 product_strategy、content_direction、reasoning、analysis、thinking 或其他额外字段。"
        "文案要从中国女性消费者购买心理出发，强调真实产品价值，不要只是复述颜色、领型、袖型、长度。"
        "小红书文案要自然，有种草感但不要像机械广告。"
        "朋友圈文案要使用自然的店主推荐方式；套装可以写'这套比较适合喜欢清爽学院感的姐妹'，"
        "单件商品应写'这件比较适合喜欢某种风格的姐妹'，但不要虚构店铺经营数据。"
        "禁止编造品牌、价格、折扣、材质成分、工艺、功能性参数、产地、库存、销量、用户评价、明星同款，"
        "也禁止把视觉推测升级为确定事实。不要固定套用'不知道今天穿什么'、'闭眼入'、'谁懂啊'等套路。"
        "不要过度使用 emoji，不要虚构真实购买案例。"
    )


def _build_marketing_user_prompt(fashion_analysis: FashionAnalysis) -> str:
    return (
        "请根据以下 FashionAnalysis JSON 生成最终营销文案。"
        "只能依据这些服装分析事实进行表达，不要重新猜测图片中不存在的信息。"
        "最终只返回 JSON object。\n\n"
        f"FashionAnalysis JSON:\n{json.dumps(fashion_analysis.to_dict(), ensure_ascii=False, indent=2)}"
    )
