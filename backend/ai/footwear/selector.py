from typing import Any

from .schemas import ShoeProfile


DEFAULT_SHOE = ShoeProfile(
    shoe_id="S001",
    shoe_name="极简小白鞋",
    shoe_type="minimalist low-top sneakers",
    shoe_color="white",
    shoe_prompt="极简纯白低帮休闲鞋，干净简洁的小白鞋造型，无明显品牌Logo，无复杂装饰，无夸张厚底，鞋型自然轻巧，适合商业女装商品摄影",
    shoe_lock="整套商品图必须始终使用同一双极简纯白低帮小白鞋。保持鞋型、颜色、鞋底高度和整体设计完全一致，不得随机更换鞋款，不得增加Logo或复杂装饰。",
)


def select_footwear(product_type: Any = "", style_tags: Any = "") -> dict[str, str]:
    """
    当前阶段固定返回极简小白鞋。

    保留 product_type 和 style_tags 参数，
    方便未来根据真实客户反馈扩展鞋履匹配规则。
    """

    return DEFAULT_SHOE.to_dict()