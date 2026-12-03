from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import PolicyConfig
from .utils import code
from .xlsx_io import CodeLists


@dataclass
class MappingReference:
    single: dict[str, dict[str, str]]
    pairs: dict[tuple[str, str], dict[str, str]]

    @classmethod
    def read(cls, directory: Path | None = None) -> MappingReference:
        directory = directory or Path(__file__).parent / 'reference'
        def rows(name: str) -> list[dict[str, str]]:
            with (directory / name).open(encoding='utf-8-sig', newline='') as f:
                reader = csv.DictReader(f, delimiter=';')
                expected = ({'MASE_CODE','SCP_OPTIONS','SCC_OPTIONS','SC_OPTIONS','GENERIC_SCP','PROPOSED_SCP','PAGE','NOTE'}
                    if name == 'mase_single.csv' else {'MASE_SUOLO','MASE_FALDA','SCP_OPTIONS','SCC_OPTIONS',
                    'PROPOSED_SCP','PROPOSED_SCC','CASE','PAGE','NOTE','REFERENCE_REVIEW'})
                if not expected <= set(reader.fieldnames or []):
                    raise ValueError(f'{name}: intestazioni mancanti {sorted(expected-set(reader.fieldnames or []))}; separatore richiesto punto e virgola')
                return list(reader)
        single_rows, pair_rows = rows('mase_single.csv'), rows('mase_pairs.csv')
        single = {r['MASE_CODE']: r for r in single_rows}
        pairs = {(r['MASE_SUOLO'], r['MASE_FALDA']): r for r in pair_rows}
        if len(single) != len(single_rows) or len(pairs) != len(pair_rows):
            raise ValueError('Chiavi duplicate nei mapping di riferimento')
        for row in pair_rows:
            if row['CASE'] not in {'1', '2', '3', '4', '5'}:
                raise ValueError(f'Caso mapping non valido: {row}')
            for proposal, options in [('PROPOSED_SCP', 'SCP_OPTIONS'), ('PROPOSED_SCC', 'SCC_OPTIONS')]:
                if row[proposal] and row[proposal] not in row[options].split('|'):
                    raise ValueError(f'Proposta fuori dalle opzioni documentate: {row}')
        return cls(single, pairs)


def _unique(options: str) -> str | None:
    values = options.split('|') if options else []
    return values[0] if len(values) == 1 and values[0] not in {'DA_DETERMINARE', 'NON_UNIVOCO'} else None


def map_mase_single_matrix(value: Any, reference: MappingReference) -> dict[str, Any]:
    c = code(value)
    row = reference.single.get(c)
    if row is None:
        return {'MASE': c, 'STATUS': 'SINGLE_CODE_NOT_IN_REFERENCE', 'SCP_CODE': None,
                'SCC_CODE': None, 'SC_CODE': None, 'NOTE': 'Codice non presente nella Tabella 3'}
    sc = _unique(row['SC_OPTIONS'])
    return {'MASE': c, 'STATUS': 'DOCUMENTED_GENERIC' if row['GENERIC_SCP'] else 'IN_REFERENCE',
        'SCP_CODE': _unique(row['SCP_OPTIONS']) or row['GENERIC_SCP'] or None,
        'SCC_CODE': _unique(row['SCC_OPTIONS']), 'SC_CODE': sc,
        'SCP_OPTIONS': row['SCP_OPTIONS'], 'SCC_OPTIONS': row['SCC_OPTIONS'], 'SC_OPTIONS': row['SC_OPTIONS'],
        'SCP_PROPOSED_CODE': row['PROPOSED_SCP'] or None,
        'SC_REQUIRES_CSC_VF_ASSUMPTION': sc in {'CmCSC', 'CMCSC'},
        'NOTE': row['NOTE'], 'SOURCE_PAGE': row['PAGE']}


def diagnostic_general_rule(soil: dict[str, Any], groundwater: dict[str, Any]) -> dict[str, Any]:
    """Solo diagnostica quando entrambi gli SCP di matrice sono determinati. Non alimenta il mapping."""
    a, b = soil.get('SCP_CODE'), groundwater.get('SCP_CODE')
    phase = None
    if a and b and str(a).isdigit() and str(b).isdigit():
        running = [int(x) for x in (a, b) if int(x) < 200]
        phase = str(min(running) if running else max(int(a), int(b)))
    rank = {'N_CON': 0, 'ATTES': 1, 'P_CON': 2, 'CONT': 3}
    sa, sb = soil.get('SCC_CODE'), groundwater.get('SCC_CODE')
    state = max((sa, sb), key=lambda x: rank[x]) if sa in rank and sb in rank else None
    return {'DIAGNOSTIC_RULE_SCP': phase, 'DIAGNOSTIC_RULE_SCC': state,
            'DIAGNOSTIC_RULE_NEVER_USED_FOR_ASSIGNMENT': True}


def map_mase_pair_to_mosaico(
    soil: Any, groundwater: Any, reference: MappingReference, lists: CodeLists,
    policy: PolicyConfig | None = None, *, input_fields_present: bool = True,
) -> dict[str, Any]:
    policy = policy or PolicyConfig()
    a, b = code(soil), code(groundwater)
    single_a, single_b = map_mase_single_matrix(a, reference), map_mase_single_matrix(b, reference)
    result: dict[str, Any] = {'MASE_SUOLO': a, 'MASE_FALDA': b, 'MAPPING_CASE': None,
        'MOSAICO_SCP_CODE': None, 'MOSAICO_SCC_CODE': None,
        'MOSAICO_SCP_LABEL': None, 'MOSAICO_SCC_LABEL': None,
        'MOSAICO_SCP_PROPOSED_CODE': None, 'MOSAICO_SCC_PROPOSED_CODE': None,
        'MOSAICO_SC_SUOLO_CODE': single_a.get('SC_CODE'), 'MOSAICO_SC_FALDA_CODE': single_b.get('SC_CODE'),
        'SC_SUOLO_CSC_VF_ASSUMPTION': single_a.get('SC_REQUIRES_CSC_VF_ASSUMPTION', False),
        'SC_FALDA_CSC_VF_ASSUMPTION': single_b.get('SC_REQUIRES_CSC_VF_ASSUMPTION', False),
        'SINGLE_SUOLO': single_a, 'SINGLE_FALDA': single_b,
        'MAPPING_STATUS': 'PAIR_NOT_IN_REFERENCE', 'MAPPING_AMBIGUOUS': True,
        'MAPPING_GENERIC': False, 'MAPPING_VALIDATED': False, 'MAPPING_REFERENCE_REQUIRES_REVIEW': False,
        'MAPPING_SOURCE_PAGE': None, 'MAPPING_NOTE': '', 'MASE_MAPPING_READY': False,
        **diagnostic_general_rule(single_a, single_b)}
    if not input_fields_present:
        result.update(MAPPING_STATUS='MISSING_INPUT_FIELDS', MAPPING_NOTE='Campi ITER non configurati o non disponibili: i vuoti non sono interpretati come codici.')
        return result
    key = (a, b)
    if key == ('0', '0') and policy.accept_zero_pair_reference:
        key = ('', '')
    elif key == ('', '') and not policy.allow_blank_pair_reference:
        result.update(MAPPING_STATUS='MISSING_MASE_VALUES', MAPPING_NOTE='Prima riga Allegato 5 non applicata ai vuoti senza autorizzazione di configurazione.')
        return result
    row = reference.pairs.get(key)
    if row is None:
        result['MAPPING_NOTE'] = 'Coppia ordinata non presente in Allegato 5. Nessuna inversione e nessuna sintesi automatica.'
        return result
    case = int(row['CASE'])
    pair_key = f'{a}|{b}'
    validated = pair_key in policy.validated_mapping_pairs
    requires_reference_review = row['REFERENCE_REVIEW'] == '1'
    reference_validated = pair_key in policy.validated_reference_pairs
    scp, scc = _unique(row['SCP_OPTIONS']), _unique(row['SCC_OPTIONS'])
    if case == 3:
        # La proposta è distinta dall'assegnazione fino a validazione esplicita.
        scp = (row['PROPOSED_SCP'] or scp) if validated else scp
        scc = (row['PROPOSED_SCC'] or scc) if validated else scc
    status = {1: 'EXACT_REFERENCE', 2: 'DOCUMENTED_GENERIC_MAPPING',
              3: 'VALIDATED_ASSUMPTION' if validated else 'ASSUMPTION_REQUIRES_VALIDATION',
              4: 'UNRESOLVED_REQUIRES_CRITERIA_AND_INFORMATION', 5: 'UNRESOLVED_REQUIRES_INFORMATION'}[case]
    ready = case in {1, 2} or (case == 3 and validated)
    if case == 2 and (not policy.accept_generic_mapping or (policy.generic_mapping_requires_validation and not validated)):
        ready = False
    if requires_reference_review and not reference_validated:
        ready = False
    result.update(MAPPING_CASE=case, MAPPING_STATUS=status,
        MOSAICO_SCP_CODE=scp, MOSAICO_SCC_CODE=scc,
        MOSAICO_SCP_PROPOSED_CODE=row['PROPOSED_SCP'] or None,
        MOSAICO_SCC_PROPOSED_CODE=row['PROPOSED_SCC'] or None,
        MAPPING_SCP_OPTIONS=row['SCP_OPTIONS'], MAPPING_SCC_OPTIONS=row['SCC_OPTIONS'],
        MAPPING_GENERIC=case == 2, MAPPING_VALIDATED=validated,
        MAPPING_REFERENCE_REQUIRES_REVIEW=requires_reference_review,
        MAPPING_REFERENCE_REVIEW_VALIDATED=reference_validated,
        MAPPING_AMBIGUOUS=case in {4, 5} or (case == 3 and not validated) or (requires_reference_review and not reference_validated),
        MAPPING_NOTE=row['NOTE'], MAPPING_SOURCE_PAGE=row['PAGE'],
        MAPPING_NOTE_MENTIONS_VALIDATION=case in {2, 3},
        MAPPING_VALIDATION_EVIDENCE=policy.validated_mapping_pairs.get(pair_key, ''),
        MAPPING_REFERENCE_VALIDATION_EVIDENCE=policy.validated_reference_pairs.get(pair_key, ''),
        MASE_MAPPING_READY=bool(ready and scp and scc))
    if scp:
        result['MOSAICO_SCP_LABEL'] = lists.resolve('D_STATO_PROC', scp)
    if scc:
        result['MOSAICO_SCC_LABEL'] = lists.resolve('D_STATO_CONT', scc)
    return result
