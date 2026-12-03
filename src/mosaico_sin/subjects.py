"""Lettura del tipo soggetto senza dedurre la legenda dei codici numerici."""
from __future__ import annotations

from typing import Any

from .config import Config
from .utils import code, normalize_name, text
from .xlsx_io import CodeLists


def resolve_subject_type(values: list[Any], config: Config, lists: CodeLists) -> dict[str, Any]:
    raw = list(dict.fromkeys(code(v) for v in values))
    result = {'SUBJECT_TYPE_SOURCE_FIELD': config.campo_tipo_soggetto,
        'SUBJECT_TYPE_SOURCE_VALUES': raw, 'SUBJECT_TYPE_LABEL': None,
        'SUBJECT_TYPE_PROPOSED_LABEL': None, 'SUBJECT_TYPE_STATUS': 'MISSING_INPUT_FIELD',
        'SUBJECT_TYPE_MAPPING_NOTE': config.nota_tipo_soggetto_mapping,
        'SUBJECT_TYPE_MAPPING_REQUIRES_VALIDATION': False}
    if not config.campo_tipo_soggetto:
        return result
    if not raw or '' in raw:
        result['SUBJECT_TYPE_STATUS'] = 'MISSING_VALUES_IN_COMPONENTS'
        return result
    labels, needs_validation = [], False
    mapping = {normalize_name(code(k)): v for k, v in config.tipo_soggetto_mapping.items()}
    for value in raw:
        try:
            label = lists.resolve('D_TIPO_SOGG', value)
        except ValueError:
            mapped = mapping.get(normalize_name(value))
            if mapped is None:
                result['SUBJECT_TYPE_STATUS'] = 'VALUE_NOT_IN_CONFIGURED_LEGEND'
                return result
            label = lists.resolve('D_TIPO_SOGG', mapped)
            needs_validation |= not config.tipo_soggetto_mapping_confermato
        labels.append(label)
    labels = list(dict.fromkeys(labels))
    if len(labels) != 1:
        result['SUBJECT_TYPE_STATUS'] = 'CONFLICTING_TYPES_WITHIN_GROUP'
        return result
    result['SUBJECT_TYPE_PROPOSED_LABEL'] = labels[0]
    result['SUBJECT_TYPE_MAPPING_REQUIRES_VALIDATION'] = needs_validation
    if needs_validation:
        result['SUBJECT_TYPE_STATUS'] = 'LEGEND_REQUIRES_VALIDATION'
    else:
        result.update(SUBJECT_TYPE_LABEL=labels[0], SUBJECT_TYPE_STATUS='RESOLVED')
    return result
