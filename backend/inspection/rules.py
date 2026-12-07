"""V2.0 stage 2: versioned inspection coverage, independent of generation."""

from dataclasses import dataclass
from types import MappingProxyType

RULESET_VERSION = 'photography_director.rules.v5-draft'


@dataclass(frozen=True)
class Rule:
    rule_id: str
    priority: str
    scope: str
    description: str


_IMAGE_RULES = (
    ('color', 'P0', '商品颜色与可见原图一致'),
    ('pattern', 'P0', '印花、纹理、条纹和格纹一致'),
    ('silhouette', 'P0', '服装轮廓和版型一致'),
    ('neckline', 'P0', '领型一致'),
    ('sleeves', 'P0', '袖长、袖型和袖口一致'),
    ('length', 'P0', '衣长和下摆一致'),
    ('details', 'P0', '纽扣、门襟、口袋、拼接及装饰一致'),
    ('front_back', 'P0', '当前角度的正背面结构有对应原图依据'),
    ('face', 'P2', '面部整体无明显畸形；不检查细微眼部表现和视线方向，正常背面不适用'),
    ('anatomy', 'P2', '人体结构无明显异常'),
    ('framing', 'P3', '人物及商品无不合理裁切'),
    ('pose', 'P3', '动作自然且符合展示要求'),
    ('visibility', 'P3', '商品处于展示主体且关键部位无遮挡'),
    ('background', 'P3', '背景符合本次摄影规划'),
    ('usability', 'P3', '具备基本电商展示价值'),
)
_SET_RULES = (
    ('color', 'P1', '四图商品颜色一致'),
    ('pattern', 'P1', '四图商品图案一致'),
    ('silhouette', 'P1', '四图商品版型一致'),
    ('length', 'P1', '四图商品衣长一致'),
    ('details', 'P1', '四图关键商品设计细节一致'),
    ('structure', 'P1', '不同角度的商品结构合理一致'),
    ('model_identity', 'P2', '可见面部特征一致，正常背面不要求面部证据'),
    ('model_body', 'P2', '体型符合既定模特参考资料'),
    ('model_hair', 'P2', '四图发型及整体人物特征一致'),
)
RULES = MappingProxyType({
    **{f'image.{key}': Rule(f'image.{key}', priority, 'IMAGE', description)
       for key, priority, description in _IMAGE_RULES},
    **{f'set.{key}': Rule(f'set.{key}', priority, 'SET', description)
       for key, priority, description in _SET_RULES},
})


def required_checks():
    """60 per-image and 9 cross-image slots, each assessed or explicitly scoped out."""
    return tuple((rule.rule_id, (index,)) for index in range(1, 5)
                 for rule in RULES.values() if rule.scope == 'IMAGE') + tuple(
        (rule.rule_id, (1, 2, 3, 4)) for rule in RULES.values() if rule.scope == 'SET')
