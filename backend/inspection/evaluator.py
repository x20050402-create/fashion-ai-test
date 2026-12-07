"""Deterministic aggregation of observations; not a vision model or an Agent.

No confidence thresholds are calibrated here. Missing required visual evidence
remains REVIEW; optional comparisons are explicitly scoped out. Actual visual
accuracy must be assessed by human labels.
"""

from datetime import datetime, timezone

from .contracts import SCHEMA_VERSION, SOURCE_IDS, identifier, parse_observations, require
from .rules import RULES, RULESET_VERSION, required_checks


def aggregate(statuses):
    values = set(statuses)
    for status in ('FAIL', 'REVIEW', 'WARNING', 'PASS'):
        if status in values:
            return status
    return 'REVIEW'


def _assess(observation, rule, available, normal_back=False):
    if not {f'image_{i}' for i in observation.image_indexes}.issubset(available):
        return 'REVIEW', 'GENERATED_SOURCE_MISSING'
    if observation.outcome == 'UNVERIFIABLE':
        return 'REVIEW', 'UNVERIFIABLE'
    if observation.confidence_level in {'LOW', 'UNKNOWN'}:
        return 'REVIEW', 'UNCERTAIN_EVIDENCE'
    if any(e.source_id not in available for e in observation.evidence):
        return 'REVIEW', 'UNAVAILABLE_EVIDENCE_REFERENCE'
    cited = {e.source_id for e in observation.evidence}
    # `visible` describes pixels only. Text snapshots (plans, body descriptions,
    # prompts) are checked for trusted availability and an explicit citation.
    visible = {e.source_id for e in observation.evidence if e.visible}
    images = {f'image_{i}' for i in observation.image_indexes}
    if rule.rule_id == 'set.model_identity' and normal_back:
        images.discard('image_2')  # Identity comparison of visible faces only.
    if not images.issubset(visible):
        return 'REVIEW', 'GENERATED_EVIDENCE_NOT_VISIBLE'
    if rule.priority == 'P0':
        if not visible & {'original_front', 'original_back'}:
            return 'REVIEW', 'ORIGINAL_EVIDENCE_NOT_VISIBLE'
        # Current four-image workflow: image 2 is the back view. Other angles
        # still require the visual tool to explicitly say UNVERIFIABLE if hidden.
        if rule.rule_id == 'image.front_back' and observation.image_indexes == (2,) and 'original_back' not in visible:
            return 'REVIEW', 'BACK_REFERENCE_REQUIRED'
        # Confirmed visual authenticity mismatch cannot be hidden by missing text
        # inputs, beauty scores or an erroneously low severity label.
        if observation.outcome == 'MISMATCH':
            return 'FAIL', 'AUTHENTICITY_MISMATCH'
    if rule.rule_id == 'image.background' and 'photography_plan' not in cited:
        return 'REVIEW', 'PLANNING_EVIDENCE_REQUIRED'
    if rule.rule_id == 'set.model_body' and 'model_reference' not in cited:
        return 'REVIEW', 'MODEL_REFERENCE_REQUIRED'
    if observation.outcome == 'MISMATCH':
        return ('FAIL' if observation.severity in {'CRITICAL', 'MAJOR'} else 'WARNING'), 'CONFIRMED_MISMATCH'
    return 'PASS', 'NO_OBSERVED_ISSUE'


def _normal_back(available, observations):
    back = observations.get(('image.front_back', (2,)))
    return ('image_2' in available and back is not None and back.outcome == 'MATCH' and
            back.confidence_level in ('HIGH', 'MEDIUM') and
            any(e.source_id == 'image_2' and e.visible for e in back.evidence))


def _scope(key, indexes, observation, available, observations):
    # Never suppress an actual missing generated image or a conflicting angle.
    if not {f'image_{i}' for i in indexes}.issubset(available):
        return None
    if (key == 'image.face' and indexes == (2,) and observation and
            observation.outcome != 'MISMATCH' and _normal_back(available, observations)):
        return 'NOT_APPLICABLE', 'BACK_FACE_NOT_APPLICABLE', '图2为正常背面展示，面部检查不适用。'
    for rule, source, reason in (
        ('image.background', 'photography_plan', '未保存摄影规划，本次未核对背景是否符合规划。'),
        ('set.model_body', 'model_reference', '未保存本次模特体型描述，本次未核对是否符合所选模特体型。'),
    ):
        if key == rule and source not in available:
            return 'NOT_CHECKED', 'OPTIONAL_REFERENCE_MISSING', reason
    return None


def _review_reason(reason_code, available):
    """Explain deterministic review gates without contradicting model claims."""
    if reason_code == 'GENERATED_SOURCE_MISSING':
        return '本次检查没有可用的目标生成图，无法完成此项核对。'
    if reason_code == 'UNVERIFIABLE':
        return '模型判断该项无法从当前图片可靠确认；这不代表已发现缺陷。'
    if reason_code == 'UNCERTAIN_EVIDENCE':
        return '模型将此项标记为低置信或无法确认；这不代表已发现缺陷。'
    if reason_code == 'UNAVAILABLE_EVIDENCE_REFERENCE':
        return '模型引用了本次未加载的资料来源，无法据此核验。'
    if reason_code == 'GENERATED_EVIDENCE_NOT_VISIBLE':
        return '模型没有为此项提供全部目标生成图的可见依据；仅有文字结论不足以自动通过。'
    if reason_code == 'ORIGINAL_EVIDENCE_NOT_VISIBLE':
        if not available & {'original_front', 'original_back'}:
            return '本次没有加载可用的商品正面或背面原图，无法确认生成图与商品是否一致。'
        return '模型没有把可用的商品正面或背面原图列为此项可见依据；“与原图一致”的文字结论不足以自动通过。'
    if reason_code == 'BACK_REFERENCE_REQUIRED':
        if 'original_back' not in available:
            return '本次未加载可用的商品背面原图，无法核对生成背面结构。'
        return '模型没有把商品背面原图列为图2背面结构的可见依据。'
    if reason_code == 'PLANNING_EVIDENCE_REQUIRED':
        return '模型没有引用本次已加载的摄影规划；背景相似不等于符合规划。'
    if reason_code == 'MODEL_REFERENCE_REQUIRED':
        return '模型没有引用本次已加载的模特体型文字参考，无法确认是否符合该要求。'
    if reason_code == 'CHECK_MISSING':
        return '模型没有返回此项检查结果，需补充检查后才能判断。'
    return None


def evaluate(inspection_id, generation_id, available_sources, payload):
    """Available sources must be supplied by a trusted future backend reader,
    never inferred from model claims or merely from a stored TOS key.
    """
    identifier(inspection_id); identifier(generation_id)
    require(isinstance(available_sources, (set, frozenset, list, tuple)) and
            all(type(s) is str and s in SOURCE_IDS for s in available_sources), 'INVALID_AVAILABLE_SOURCES')
    available = frozenset(available_sources)
    observations = {(o.rule_id, o.image_indexes): o for o in parse_observations(payload)}
    checks = []
    for key, indexes in required_checks():
        rule = RULES[key]
        observation = observations.get((key, indexes))
        scope = _scope(key, indexes, observation, available, observations)
        status, reason_code = scope[:2] if scope else (
            _assess(observation, rule, available, _normal_back(available, observations)) if observation else ('REVIEW', 'CHECK_MISSING'))
        checks.append({'rule_id': key, 'priority': rule.priority, 'image_indexes': list(indexes),
                       'status': status, 'reason_code': reason_code,
                       'severity': observation.severity if observation and not scope else 'INFO',
                       'confidence_level': observation.confidence_level if observation and not scope and
                           observation.outcome != 'UNVERIFIABLE' else 'UNKNOWN',
                       'location': observation.location if observation else '位置待确认',
                       'location_uncertain': observation.location_uncertain if observation else True,
                       'reason': scope[2] if scope else (observation.reason if observation else '该检查项目未返回结果，需人工复核。'),
                       'evidence': [e.to_dict() for e in observation.evidence] if observation and not scope else []})
        if key == 'set.model_identity' and _normal_back(available, observations):
            checks[-1]['scope_note'] = '仅比较图1、图3、图4的可见面部；正常背面图2不要求面部证据。'
        if status == 'REVIEW':
            explanation = _review_reason(reason_code, available)
            if explanation:
                if observation:
                    checks[-1]['observation_reason'] = checks[-1]['reason']
                checks[-1]['reason'] = explanation
    image_results = []
    for index in range(1, 5):
        single = [c for c in checks if c['image_indexes'] == [index]]
        image_results.append({'image_index': index, 'status': aggregate(c['status'] for c in single),
            'product_authenticity_status': aggregate(c['status'] for c in single if c['priority'] == 'P0'),
            'photography_quality_status': aggregate(c['status'] for c in single if c['priority'] != 'P0'),
            'manual_review_required': any(c['status'] == 'REVIEW' for c in single), 'checks': single})
    overall = aggregate(c['status'] for c in checks)
    missing = sorted(SOURCE_IDS - available)
    notes = []
    for source, message in (
        ('fashion_analysis', '未保存商品分析；商品外观仍以原始图片为依据。'),
        ('photography_plan', '未保存摄影规划；不判断背景是否符合原规划。'),
        ('model_reference', '未保存模特体型描述；不判断是否符合所选模特体型，仍检查四图人物一致性。'),
        ('executed_prompts', '未保存最终执行 Prompt；不判断是否符合逐图提示词要求。'),
        ('selection', '动作或鞋履快照不完整；只核对已有明确要求，缺项不判定符合预设。'),
    ):
        if source not in available:
            notes.append({'source_id': source, 'reason': message})
    severity_order = {'INFO': 0, 'MINOR': 1, 'MAJOR': 2, 'CRITICAL': 3}
    severity = max((c['severity'] for c in checks if c['status'] in {'WARNING', 'FAIL'}),
                   key=severity_order.get, default='INFO')
    return {'schema_version': SCHEMA_VERSION, 'ruleset_version': RULESET_VERSION,
            'inspection_id': inspection_id, 'generation_id': generation_id, 'inspection_status': 'COMPLETED',
            'overall_status': overall,
            'product_authenticity_status': aggregate(c['status'] for c in checks if c['priority'] in {'P0', 'P1'}),
            'image_results': image_results,
            'cross_image_results': [c for c in checks if len(c['image_indexes']) == 4],
            'detected_issues': [c for c in checks if c['status'] in {'WARNING', 'FAIL', 'REVIEW'}],
            'coverage_notes': notes,
            'coverage_counts': {s: sum(c['status'] == s for c in checks) for s in
                                ('PASS', 'WARNING', 'FAIL', 'REVIEW', 'NOT_CHECKED', 'NOT_APPLICABLE')},
            'severity': severity,
            'manual_review_required': any(c['status'] == 'REVIEW' for c in checks),
            'confidence_level': 'UNKNOWN' if any(c['status'] == 'REVIEW' for c in checks) else
                                ('MEDIUM' if any(c['confidence_level'] == 'MEDIUM' for c in checks) else 'HIGH'),
            'available_sources': sorted(available),
            'missing_sources': missing,
            'inspection_summary': {'PASS': '本次已检查范围内未发现明确问题；未检查和不适用项目不计为通过。',
                'WARNING': '发现轻微问题，详见逐项证据。', 'FAIL': '发现有证据支持的质量问题，详见逐项结论。',
                'REVIEW': '检查证据或覆盖不足，需要人工复核。'}[overall],
            'created_at': datetime.now(timezone.utc).isoformat()}
