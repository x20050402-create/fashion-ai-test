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
    product_type_text = str(product_type or "").lower()
    style_tags_text = _normalize_style_tags(style_tags)
    info = product_type_text + " " + style_tags_text

    shoe = DEFAULT_SHOE

    if (
        (
            "连衣裙" in info
            or "裙" in info
            or "dress" in info
            or "skirt" in info
        )
        and (
            "夏" in info
            or "轻盈" in info
            or "度假" in info
            or "清凉" in info
        )
    ):
        shoe = ShoeProfile(
            shoe_id="S004",
            shoe_name="极简细带凉鞋",
            shoe_type="minimalist flat strap sandals",
            shoe_color="neutral beige",
            shoe_prompt="极简裸米色细带平底凉鞋，鞋型纤细自然，设计简洁，无明显Logo，无复杂装饰，无夸张高跟，适合夏季女装和裙装商业摄影",
            shoe_lock="整套商品图必须始终使用同一双裸米色极简细带平底凉鞋。保持鞋型、颜色、鞋带结构和鞋底高度完全一致，不得随机更换鞋款。",
        )
    elif (
        "大衣" in info
        or "外套" in info
        or "风衣" in info
        or "针织" in info
        or "秋冬" in info
        or "冬季" in info
    ) and "运动" not in info:
        shoe = ShoeProfile(
            shoe_id="S005",
            shoe_name="简约短靴",
            shoe_type="minimalist ankle boots",
            shoe_color="black",
            shoe_prompt="简约黑色低跟短靴，鞋型利落克制，无明显Logo，无铆钉，无复杂金属装饰，无厚重防水台，适合秋冬女装商业摄影",
            shoe_lock="整套商品图必须始终使用同一双黑色简约低跟短靴。保持鞋型、颜色、靴筒高度和鞋跟高度完全一致，不得随机更换鞋款。",
        )
    elif (
        "西装" in info
        or "衬衫" in info
        or "通勤" in info
        or "职场" in info
        or "知性" in info
        or "商务" in info
        or "轻熟" in info
    ):
        shoe = ShoeProfile(
            shoe_id="S002",
            shoe_name="简约乐福鞋",
            shoe_type="minimalist loafers",
            shoe_color="black",
            shoe_prompt="简约黑色低跟乐福鞋，鞋型利落纤细，设计克制，无明显Logo，无复杂金属装饰，无厚重鞋底，适合通勤和知性女装商业摄影",
            shoe_lock="整套商品图必须始终使用同一双黑色简约低跟乐福鞋。保持鞋型、颜色、鞋底高度和整体设计完全一致，不得随机更换鞋款。",
        )
    elif (
        "连衣裙" in info
        or "半身裙" in info
        or "裙装" in info
        or "温柔" in info
        or "优雅" in info
        or "淑女" in info
    ):
        shoe = ShoeProfile(
            shoe_id="S003",
            shoe_name="米色平底单鞋",
            shoe_type="minimalist ballet flats",
            shoe_color="neutral beige",
            shoe_prompt="简约裸米色平底单鞋，鞋型轻巧纤细，低调自然，无明显Logo，无复杂蝴蝶结或装饰，适合温柔、日常、裙装商业摄影",
            shoe_lock="整套商品图必须始终使用同一双裸米色简约平底单鞋。保持鞋型、颜色和整体设计完全一致，不得随机更换鞋款。",
        )

    return shoe.to_dict()


def _normalize_style_tags(style_tags: Any) -> str:
    if isinstance(style_tags, list):
        return " ".join(str(tag) for tag in style_tags).lower()
    return str(style_tags or "").lower()
