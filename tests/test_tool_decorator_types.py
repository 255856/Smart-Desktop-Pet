"""工具装饰器应解析延迟注解并保留嵌套参数类型。"""
from __future__ import annotations

from typing import Optional

from app.engine.tools._decorator import _function_to_json_schema


def test_deferred_annotations_and_optional_containers():
    def sample(action: str, count: int, enabled: bool = True,
               args: Optional[dict] = None, rows: list[list[int]] | None = None,
               labels: list = None):
        pass

    schema = _function_to_json_schema(sample)
    props = schema['properties']
    assert props['action']['type'] == 'string'
    assert props['count']['type'] == 'integer'
    assert props['enabled'] == {'type': 'boolean', 'default': True}
    assert props['args']['type'] == 'object'
    assert props['rows'] == {'type': 'array', 'items': {
        'type': 'array', 'items': {'type': 'integer'}}}
    assert props['labels'] == {'type': 'array', 'items': {'type': 'string'}}
    assert schema['required'] == ['action', 'count']


def test_unannotated_required_parameter_stays_required():
    def sample(value, fallback='default'):
        pass

    schema = _function_to_json_schema(sample)
    assert schema['required'] == ['value']
    assert schema['properties']['fallback']['default'] == 'default'
