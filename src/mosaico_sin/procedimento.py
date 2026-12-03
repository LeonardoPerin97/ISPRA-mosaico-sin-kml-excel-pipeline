from __future__ import annotations

import logging
import math
import re
from datetime import date, datetime
from typing import Any

import geopandas as gpd
import pandas as pd
from pyproj import CRS, Transformer

from .config import Config
from .mapping import MappingReference, map_mase_pair_to_mosaico
from .subjects import resolve_subject_type
from .utils import code, normalize_name, text, unique_values
from .xlsx_io import CodeLists, TemplateSchema, col_number

LOG = logging.getLogger(__name__)

# Mappatura esplicita per tutte le colonne informative del modello 5.4.
# None = nessuna fonte implicita; extra_field_mapping/constants/overrides possono fornire il dato.
TEMPLATE_MAPPING: dict[str, str | None] = {
    'Codice del procedimento': 'ID_AREA',
    'ARPA/APPA competente': 'SIN.ARPA/APPA competente',
    'Autorità Competente': 'SIN.Autorità Competente',
    'Codice Comune Principale': 'MUNICIPALITY_MAIN_CODE_FROM_FINAL_PERIMETER',
    'Sito che interessa più comuni': 'MUNICIPALITY_MULTIPLE_FROM_FINAL_PERIMETER',
    'Codice primo Comune secondario': 'MUNICIPALITY_SECONDARY_CODES_IF_PRIMARY_RESOLVED',
    'Codice secondo Comune secondario': 'MUNICIPALITY_SECONDARY_CODES_IF_PRIMARY_RESOLVED',
    'Indirizzo': 'NOME_AREA_KML',
    'Data di attivazione': 'SIN.Data di attivazione',
    'Data di chiusura': None,
    'Motivo Inserimento': 'SIN.Motivo Inserimento',
    'Codice SIN attuale': 'SIN.Codice SIN attuale',
    'Codice Regionale del procedimento originante (procedimento padre)': None,
    'Coordinate convenzionali': 'POLICY.NO_FOR_POLYGON_CENTROID',
    'Latitudine decimale oppure Y Metrica': 'CENTROID_OUTPUT_Y',
    'Longitudine decimale oppure X Metrica': 'CENTROID_OUTPUT_X',
    'Sistema di riferimento': 'OUTPUT_CRS_CODE_LIST_LABEL',
    'Area della perimetrazione amministrativa (mq)': 'FINAL_GEOMETRY_AREA_OR_OMITTED_WITH_VECTOR',
    'Area Perimetrazione Tecnica indagini preliminari (mq)': None,
    'Area Perimetrazione Tecnica caratterizzazione (mq)': None,
    'Area Perimetrazione Tecnica >CSC (mq)': None,
    'Area Perimetrazione Tecnica intervento (mq)': None,
    'Tipo corrente del procedimento': None,
    'Gruppo Stato': 'CODE_LIST.GROUP_OF_SCP',
    'Stato corrente del procedimento': 'MOSAICO_SCP_LABEL',
    'Macro Tipo Attività': None,
    'Tipo Attività': None,
    'Sorgente inquinamento': None,
    'Data inizio ricerca responsabile': None,
    'Data fine ricerca responsabile': None,
    'Sito orfano': None,
    'Tipo soggetto': 'CONFIGURED_SOURCE_FIELD_AND_VERIFIED_LEGEND',
    'Ruolo soggetto': None,
    'Stato concentrazione suolo': 'MOSAICO_SC_SUOLO_CODE_IF_SUPPORTED_AND_VALIDATED',
    'Stato concentrazione acque': 'MOSAICO_SC_FALDA_CODE_IF_SUPPORTED_AND_VALIDATED',
    'Limiti di riferimento attuale suolo': None,
    'Limiti di riferimento obiettivo suolo': None,
    'Stato corrente della contaminazione': 'MOSAICO_SCC_LABEL',
}

PROTECTED_FIELDS = {'Codice del procedimento', 'Indirizzo', 'Coordinate convenzionali',
    'Latitudine decimale oppure Y Metrica', 'Longitudine decimale oppure X Metrica', 'Sistema di riferimento',
    'Gruppo Stato', 'Stato corrente del procedimento', 'Stato corrente della contaminazione'}


def select_output_crs(analysis_crs: CRS, requested: str | None, lists: CodeLists,
                      config: Config) -> tuple[CRS, str, str]:
    supported = {}
    for label in lists.lists['D_SISTEMA_RIF'].values():
        match = re.search(r'EPSG:\s*(\d+)', label)
        if match:
            supported[int(match[1])] = label
    target = CRS.from_user_input(requested) if requested else analysis_crs
    epsg = target.to_epsg()
    note = ''
    if epsg not in supported:
        if config.policy.unsupported_output_crs == 'error':
            raise ValueError(f'CRS output {target} non ammesso dalla code list del template')
        fallback = analysis_crs.to_epsg()
        fallback = fallback if fallback in supported else 4326
        note = f'OUTPUT_CRS_FALLBACK: richiesto {target}, utilizzato EPSG:{fallback} ammesso dal template'
        LOG.warning(note)
        target, epsg = CRS.from_epsg(fallback), fallback
    return target, supported[epsg], note


def aggregate_attribute(features: pd.DataFrame, rows: list[int], field: str | None) -> tuple[Any, bool, list[str]]:
    if field is None or not rows:
        return None, False, []
    if field not in features:
        raise ValueError(f'Campo input assente: {field}')
    subset = features[features['_SRC_ROW'].isin(rows)]
    values = unique_values(subset[field], include_blank=True)
    # Una componente con dato assente non viene coperta dal valore presente nelle altre.
    if len(values) != 1:
        return None, len(values) > 1, values
    original = subset[field].iloc[0]
    return original if text(original) else None, False, values


def _date_value(value: Any) -> date | None:
    if not text(value):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    for fmt in ('%Y-%m-%d', '%d/%m/%Y'):
        try:
            return datetime.strptime(text(value), fmt).date()
        except ValueError:
            continue
    raise ValueError(f'Data non interpretabile: {value!r}. Usare ISO YYYY-MM-DD.')


def _set_by_field(values: dict[str, Any], schema: TemplateSchema, field: str, value: Any) -> None:
    values[schema.col(field)] = value


def resolve_perimeter_fields(features: pd.DataFrame, source_rows: list[int], config: Config,
                              lists: CodeLists) -> dict[str, Any]:
    perimeter_type, type_conflict, type_values = aggregate_attribute(features, source_rows, config.campo_tipo_perim)
    perimeter_date, date_conflict, date_values = aggregate_attribute(features, source_rows, config.campo_data_aggiornamento)
    errors = []
    try:
        if type_conflict:
            raise ValueError('TIPO_PERIM discordante tra componenti')
        type_code = lists.inverse('D_TIPO_PERIM', perimeter_type) if text(perimeter_type) else config.policy.tipo_perimetrazione
    except ValueError as exc:
        type_code = None
        errors.append(str(exc))
    try:
        if date_conflict:
            raise ValueError('DATA_AGG discordante tra componenti')
        update_date = _date_value(perimeter_date) if text(perimeter_date) else (
            _date_value(config.data_aggiornamento) if config.data_aggiornamento_confermata else None)
    except ValueError as exc:
        update_date = None
        errors.append(str(exc))
    return {'PERIM_TIPO': type_code, 'PERIM_DATA_AGG': update_date, 'PERIM_FIELD_ERRORS': errors,
        'PERIM_TYPE_SOURCE': f'INPUT_FIELD:{config.campo_tipo_perim}' if text(perimeter_type) else 'EXPLICIT_CONFIG_DEFAULT',
        'PERIM_DATE_SOURCE': f'INPUT_FIELD:{config.campo_data_aggiornamento}' if text(perimeter_date) else (
            'CONFIRMED_CONFIG_DATE' if config.data_aggiornamento and config.data_aggiornamento_confermata else 'MISSING_NO_DATE_INVENTED'),
        'PERIM_TYPE_SOURCE_VALUES': type_values, 'PERIM_DATE_SOURCE_VALUES': date_values}


def validate_required_fields(values: dict[str, Any], schema: TemplateSchema) -> dict[str, Any]:
    """Obblighi da intestazioni/controlli del modello, più condizioni esplicite delle note."""
    required = set(schema.required_columns)
    get = lambda field: values.get(schema.col(field))
    if get('Coordinate convenzionali') == 'NO':
        required.update(schema.col(f) for f in ['Latitudine decimale oppure Y Metrica',
            'Longitudine decimale oppure X Metrica', 'Sistema di riferimento'])
    if get('Sito che interessa più comuni') == 'SI':
        required.add(schema.col('Codice primo Comune secondario'))
    # Regole del foglio SOGGETTO applicate anche ai valori correnti di PROCEDIMENTO.
    if text(get('Tipo soggetto')) or text(get('Ruolo soggetto')):
        required.update(schema.col(f) for f in ['Tipo soggetto', 'Ruolo soggetto'])
    missing = sorted((c for c in required if not text(values.get(c))), key=col_number)
    names = [f'{schema.headers[c]} [{c}]' for c in missing]
    return {'REQUIRED_FIELDS_COMPLETE': not missing, 'MISSING_REQUIRED_FIELDS': names,
            'MISSING_REQUIRED_COLUMNS': missing, 'N_MISSING_REQUIRED_FIELDS': len(missing),
            'REQUIRED_COLUMNS_EFFECTIVE': sorted(required, key=col_number)}


def _validate_template_values(values: dict[str, Any], schema: TemplateSchema,
                              comuni: set[str], output_crs: CRS) -> list[str]:
    errors = []
    for col, value in values.items():
        if not text(value):
            continue
        if col in schema.field_domains:
            try:
                accepted = schema.code_lists.resolve(schema.field_domains[col], value)
                if accepted != value:
                    errors.append(f'{schema.headers[col]}: non è la descrizione accettata dal menu')
            except ValueError as exc:
                errors.append(str(exc))
        for rule in schema.numeric_constraints.get(col, []):
            typ, op = rule['TYPE'], rule['OPERATOR']
            if typ == 'date':
                continue  # Date interpretate e validate qui sotto, non stringhe seriali.
            try:
                numeric = len(text(value)) if typ == 'textLength' else float(value)
                if not math.isfinite(numeric) or (typ == 'whole' and numeric != int(numeric)):
                    errors.append(f'{schema.headers[col]}: valore non intero/finito previsto dalla convalida')
                    continue
                lo = float(rule['LOWER']) if rule['LOWER'] else None
                hi = float(rule['UPPER']) if rule['UPPER'] else None
                valid = {'between': lambda: (lo is None or numeric >= lo) and (hi is None or numeric <= hi),
                         'greaterThan': lambda: numeric > lo,
                         'greaterThanOrEqual': lambda: numeric >= lo,
                         'lessThan': lambda: numeric < lo,
                         'lessThanOrEqual': lambda: numeric <= lo,
                         'equal': lambda: numeric == lo,
                         'notEqual': lambda: numeric != lo,
                         'notBetween': lambda: not ((lo is None or numeric >= lo) and (hi is None or numeric <= hi))}
                if op not in valid or not valid[op]():
                    errors.append(f'{schema.headers[col]}: violata convalida {typ}/{op} ({rule["LOWER"]}, {rule["UPPER"]})')
            except (TypeError, ValueError):
                errors.append(f'{schema.headers[col]}: valore non interpretabile per convalida {typ}')
    def get(field: str) -> Any:
        return values.get(schema.col(field))
    for field in ['Codice Comune Principale', 'Codice primo Comune secondario', 'Codice secondo Comune secondario']:
        value = text(get(field))
        if value and (not re.fullmatch(r'\d{6}', value) or value not in comuni):
            errors.append(f'{field}: {value!r} assente nell’elenco COMUNI del template o non è testo di 6 cifre')
    if get('Sito che interessa più comuni') == 'NO' and any(text(get(f)) for f in
            ['Codice primo Comune secondario', 'Codice secondo Comune secondario']):
        errors.append('Comuni secondari presenti ma Sito che interessa più comuni=NO')
    if len(text(get('Codice del procedimento'))) > 50:
        errors.append('Codice procedimento oltre i 50 caratteri ammessi dal template')
    if len(text(get('Indirizzo'))) > 1024:
        errors.append('Indirizzo oltre i 1024 caratteri ammessi dal template')
    scp = schema.code_lists.inverse('D_STATO_PROC', get('Stato corrente del procedimento'))
    if scp:
        checks = [('Tipo corrente del procedimento', 'D_TIPO_PROC', 'TYPE'),
                  ('Stato corrente della contaminazione', 'D_STATO_CONT', 'SCC'),
                  ('Stato concentrazione suolo', 'D_STATO_CONC', 'SC_SUOLO'),
                  ('Stato concentrazione acque', 'D_STATO_CONC', 'SC_FALDA'),
                  ('Limiti di riferimento attuale suolo', 'D_LIMSUO', 'LIMITS'),
                  ('Limiti di riferimento obiettivo suolo', 'D_LIMSUO', 'LIMITS')]
        for field, domain, table in checks:
            value = get(field)
            if text(value):
                try:
                    vcode = schema.code_lists.inverse(domain, value)
                    if vcode not in schema.rules[table].get(scp, set()):
                        errors.append(f'Coerenza {table}: SCP {scp} incompatibile con {vcode}')
                except ValueError as exc:
                    errors.append(str(exc))
        soil = schema.code_lists.inverse('D_STATO_CONC', get('Stato concentrazione suolo'))
        ground = schema.code_lists.inverse('D_STATO_CONC', get('Stato concentrazione acque'))
        if soil and ground:
            if soil == ground == '999':
                errors.append('Regole template: entrambe le matrici non coinvolte')
            if int(scp) <= 50 and soil == ground == 'CmCSC':
                errors.append('Regole template: C<CSC non contemporaneamente per entrambe con SCP<=50')
            if scp == '60' and not {soil, ground} & {'CMCSC', 'CMVF'}:
                errors.append('Regole template SCP60: almeno una matrice deve avere C>CSC o C>VF')
            if scp == '70' and not (soil == 'CMCSR' or ground in {'CMCSR', 'CMCSC', 'CMVF'}):
                errors.append('Regole template SCP70: concentrazioni non coerenti')
            if scp in {'80', '90', '100', '110', '120', '130', '135'} and not {soil, ground} & {'CMCSC', 'CMVF', 'CMCSR'}:
                errors.append('Regole template interventi: almeno una matrice deve superare CSC/VF/CSR')
            if scp in {'220', '230'} and 'CmCSR' not in {soil, ground}:
                errors.append('Regole template SCP220/230: almeno una matrice deve avere C<CSR')
    activation, closure = get('Data di attivazione'), get('Data di chiusura')
    for field in ['Data di attivazione', 'Data di chiusura', 'Data inizio ricerca responsabile', 'Data fine ricerca responsabile']:
        v = get(field)
        if v is not None and (not isinstance(v, date) or v < date(1900,1,1) or v > date.today()):
            errors.append(f'{field}: data non valida o futura rispetto all’esecuzione')
    if isinstance(activation, date) and isinstance(closure, date) and closure < activation:
        errors.append('Data di chiusura precedente alla data di attivazione')
    x, y = get('Longitudine decimale oppure X Metrica'), get('Latitudine decimale oppure Y Metrica')
    if x is not None and y is not None:
        if not 0 <= float(y) <= 10000000 or not 1 <= float(x) <= 10000000:
            errors.append('Coordinate fuori dai limiti di convalida del template allegato')
        if output_crs.is_geographic and (abs(float(x)) > 180 or abs(float(y)) > 90):
            errors.append('Coordinate geografiche fuori intervallo')
    return errors


def read_record_overrides(config: Config, schema: TemplateSchema) -> dict[str, dict[str, str]]:
    """Legge integrazioni per ID KML, con fonte obbligatoria per ogni modifica."""
    if not config.record_overrides_csv:
        return {}
    df = pd.read_csv(config.record_overrides_csv, sep=config.csv_separator, dtype=str, keep_default_na=False)
    if 'ID_AREA' not in df:
        raise ValueError('Override: colonna ID_AREA obbligatoria')
    df['ID_AREA'] = df.ID_AREA.map(text)
    if df.ID_AREA.eq('').any() or df.ID_AREA.duplicated().any():
        raise ValueError('Override: ID_AREA obbligatorio, valorizzato e univoco')
    for field in df.columns:
        if field not in {'ID_AREA', 'EVIDENZA'}:
            schema.col(field)
            if normalize_name(field) in {normalize_name(f) for f in PROTECTED_FIELDS}:
                raise ValueError(f'Override vietato per dato derivato: {field}. Modificare la politica pertinente, non le celle.')
    for row in df.to_dict('records'):
        changed = any(text(value) for field, value in row.items() if field not in {'ID_AREA', 'EVIDENZA'})
        if changed and not text(row.get('EVIDENZA')):
            raise ValueError(f"Override {row['ID_AREA']}: EVIDENZA obbligatoria per le integrazioni")
    return {r['ID_AREA']: {k: v for k, v in r.items() if k != 'ID_AREA'} for r in df.to_dict('records')}


def build_mosaico_procedimento_table(
    groups: gpd.GeoDataFrame, features: gpd.GeoDataFrame, defaults: dict[str, Any],
    reference: MappingReference, schema: TemplateSchema, config: Config,
    output_crs: CRS, output_crs_label: str, *,
    mapping_by_source_row: dict[int, dict[str, Any]] | None = None,
) -> tuple[gpd.GeoDataFrame, list[dict[str, Any]]]:
    result = []
    exported_rows = []
    overrides = read_record_overrides(config, schema)
    known_kml_ids = set(groups.loc[groups.ROW_SIDE.eq('KML'), 'KML_ID'])
    if set(overrides) - known_kml_ids:
        raise ValueError(f'Override per ID KML assenti: {sorted(set(overrides)-known_kml_ids)}')
    for field in [*config.extra_field_mapping, *config.template_constants, *config.template_defaults]:
        schema.col(field)
        if normalize_name(field) in {normalize_name(f) for f in PROTECTED_FIELDS}:
            raise ValueError(f'Campo derivato non sostituibile con costanti/campi esterni: {field}')
    if schema.mode != 'INSERIMENTO':
        raise ValueError(f'Template in modalità {schema.mode}. La pipeline richiede il contratto completo di INSERIMENTO, non interpreta automaticamente requisiti ridotti di aggiornamento.')
    comuni = {text(v) for row in schema.archive.rows('COMUNI').values() for c, v in row.items() if c == 'D' and re.fullmatch(r'\d{6}', text(v))}
    transformer = Transformer.from_crs(groups.crs, output_crs, always_xy=True)
    mapping_field_cols = {schema.col(f) for f in ['Stato corrente del procedimento', 'Gruppo Stato', 'Stato corrente della contaminazione']}
    sin_values = {normalize_name(k): v for k, v in defaults.items()}
    for row in groups.to_dict('records'):
        source_rows = row.get('SHP_SOURCE_ROWS', [])
        conflicts = []
        if mapping_by_source_row is not None:
            if len(source_rows) != 1 or source_rows[0] not in mapping_by_source_row:
                raise ValueError(f"{config.sin}: mapping di riga assente o ambiguo per ID {row.get('ID_AREA')}")
            mapped = mapping_by_source_row[source_rows[0]]
            soil_values, ground_values = [mapped['MASE_SUOLO']], [mapped['MASE_FALDA']]
        else:
            soil, soil_conflict, soil_values = aggregate_attribute(features, source_rows, config.campo_iter_suolo)
            ground, ground_conflict, ground_values = aggregate_attribute(features, source_rows, config.campo_iter_falda)
            mapped = map_mase_pair_to_mosaico(soil, ground, reference, schema.code_lists, config.policy,
                input_fields_present=bool(config.campo_iter_suolo and config.campo_iter_falda and source_rows))
            if soil_conflict or ground_conflict:
                mapped.update(MAPPING_STATUS='CONFLICTING_MASE_VALUES_WITHIN_GROUP', MASE_MAPPING_READY=False,
                              MAPPING_AMBIGUOUS=True, MOSAICO_SCP_CODE=None, MOSAICO_SCC_CODE=None,
                              MOSAICO_SCP_LABEL=None, MOSAICO_SCC_LABEL=None,
                              MAPPING_NOTE='Codici MASE discordanti tra componenti: nessuna selezione del primo valore.')
        row.update(mapped, MASE_SUOLO_SOURCE_VALUES=soil_values, MASE_FALDA_SOURCE_VALUES=ground_values)
        row.update(resolve_perimeter_fields(features, source_rows, config, schema.code_lists))
        values: dict[str, Any] = {}
        provenance: dict[str, str] = {}
        for field, source in TEMPLATE_MAPPING.items():
            if source and source.startswith('SIN.'):
                v = sin_values.get(normalize_name(field))
                _set_by_field(values, schema, field, v)
                provenance[field] = 'SIN_DEFAULT:' + defaults['SIN_SOURCE_CELLS'].get(field, field)
        _set_by_field(values, schema, 'Codice del procedimento', row.get('ID_AREA') or None)
        _set_by_field(values, schema, 'Indirizzo', row.get('NOME_AREA_KML') or None)
        provenance['Codice del procedimento'] = 'KML_EXTENDED_DATA_ID_IF_UNIQUE'
        provenance['Indirizzo'] = 'KML_EXTENDED_DATA_NOMEAREA_IF_UNIQUE_WITHIN_ID'
        pending = []
        if config.policy.require_dataset_date_for_ready and not row['PERIM_DATA_AGG']:
            pending.append('dataset_update_date')
        secondary = row.get('MUNICIPALITY_SECONDARY_CODES') or []
        for field, value in [('Codice Comune Principale', row.get('MUNICIPALITY_MAIN_CODE')),
                             ('Sito che interessa più comuni', row.get('MUNICIPALITY_MULTIPLE')),
                             ('Codice primo Comune secondario', secondary[0] if secondary else None),
                             ('Codice secondo Comune secondario', secondary[1] if len(secondary) > 1 else None)]:
            if value is not None:
                _set_by_field(values, schema, field, value)
                provenance[field] = 'FINAL_PERIMETER_INTERSECTION_WITH_MUNICIPAL_POLYGONS'
        subject_values = unique_values(features.loc[features['_SRC_ROW'].isin(source_rows), config.campo_tipo_soggetto],
            include_blank=True) if config.campo_tipo_soggetto else []
        subject = resolve_subject_type(subject_values, config, schema.code_lists)
        row.update(subject)
        if config.campo_tipo_soggetto:
            _set_by_field(values, schema, 'Tipo soggetto', subject['SUBJECT_TYPE_LABEL'])
            provenance['Tipo soggetto'] = f'INPUT_SUBJECT_TYPE_FIELD:{config.campo_tipo_soggetto}'
        if row.get('ID_AREA') and row.get('geometry') is not None and not row['geometry'].is_empty:
            centroid = row['geometry'].centroid  # CRS metrico di analisi, mai lon/lat.
            x, y = transformer.transform(centroid.x, centroid.y)
            for field, value in [('Coordinate convenzionali', 'NO'), ('Latitudine decimale oppure Y Metrica', y),
                                 ('Longitudine decimale oppure X Metrica', x), ('Sistema di riferimento', output_crs_label)]:
                _set_by_field(values, schema, field, value)
                provenance[field] = 'CENTROID_OF_FINAL_ASSOCIATED_SHP_GEOMETRY'
            row['CENTROID_INSIDE_FINAL_GEOMETRY'] = bool(row['geometry'].covers(centroid))
            row['CENTROID_ANALYSIS_X'], row['CENTROID_ANALYSIS_Y'] = centroid.x, centroid.y
            row['CENTROID_OUTPUT_X'], row['CENTROID_OUTPUT_Y'] = x, y
            if config.policy.integer_template_area == 'round_documented':
                area = int(round(row['geometry'].area))
                _set_by_field(values, schema, 'Area della perimetrazione amministrativa (mq)', area if area >= 10 else None)
            row['AREA_EXACT_M2'] = row['geometry'].area
        for field, source_field in config.extra_field_mapping.items():
            v, conflict, original_values = aggregate_attribute(features, source_rows, source_field)
            _set_by_field(values, schema, field, v)
            provenance[field] = f'INPUT_FIELD:{source_field}'
            if conflict:
                conflicts.append({'FIELD': field, 'SOURCE_FIELD': source_field, 'VALUES': original_values})
        for field, value in config.template_defaults.items():
            if not text(values.get(schema.col(field))):
                _set_by_field(values, schema, field, value)
                provenance[field] = 'EXPLICIT_USER_DEFAULT:' + config.template_defaults_notes.get(field, 'USER_CONFIGURED_DEFAULT')
        for field, value in config.template_constants.items():
            _set_by_field(values, schema, field, value)
            provenance[field] = 'EXPLICIT_CONFIG_CONSTANT:' + config.template_constants_notes.get(field, 'USER_CONFIGURED_VALUE')
        override = overrides.get(text(row.get('KML_ID')), {}) if row['ROW_SIDE'] == 'KML' else {}
        for field, value in override.items():
            if field == 'EVIDENZA' or not text(value):
                continue
            _set_by_field(values, schema, field, value)
            provenance[field] = 'RECORD_OVERRIDE:' + override.get('EVIDENZA', 'USER_PROVIDED_DATA')
        if (subject['SUBJECT_TYPE_MAPPING_REQUIRES_VALIDATION'] and
                provenance.get('Tipo soggetto', '').startswith('INPUT_SUBJECT_TYPE_FIELD:')):
            pending.append('subject_type_numeric_legend')
        sin_pending = []
        for field, key in [('ARPA/APPA competente', 'sin_arpa'), ('Autorità Competente', 'sin_authority'),
                           ('Data di attivazione', 'sin_activation_date'), ('Motivo Inserimento', 'sin_reason')]:
            if provenance.get(field, '').startswith('SIN_DEFAULT:') and not config.policy.validated_assumptions.get(key):
                sin_pending.append(key)
        if defaults['SIN_HAS_SPECIFIC_EXCEPTION'] and not config.policy.validated_assumptions.get('sin_specific_notes'):
            sin_pending.append('sin_specific_notes')
        if config.policy.sin_defaults_require_validation:
            pending.extend(sin_pending)
        if row['PERIM_TIPO'] == 'AMM' and row['PERIM_TYPE_SOURCE'] == 'EXPLICIT_CONFIG_DEFAULT' and not config.policy.validated_assumptions.get('tipo_perim_amm'):
            pending.append('tipo_perim_amm')
        for field, val in [('Stato corrente del procedimento', mapped['MOSAICO_SCP_LABEL']),
                           ('Stato corrente della contaminazione', mapped['MOSAICO_SCC_LABEL'])]:
            _set_by_field(values, schema, field, val)
            provenance[field] = 'PDF_ALLEGATO_5_ORDERED_PAIR'
        if mapped['MOSAICO_SCP_CODE']:
            _set_by_field(values, schema, 'Gruppo Stato', schema.code_lists.groups.get(('D_STATO_PROC', mapped['MOSAICO_SCP_CODE'])))
        for field, key, flag in [('Stato concentrazione suolo', 'MOSAICO_SC_SUOLO_CODE', 'SC_SUOLO_CSC_VF_ASSUMPTION'),
                                 ('Stato concentrazione acque', 'MOSAICO_SC_FALDA_CODE', 'SC_FALDA_CSC_VF_ASSUMPTION')]:
            if schema.col(field) not in values:
                sc = mapped[key]
                if mapped.get(flag) and not config.policy.validated_assumptions.get('sc_csc_vs_vf'):
                    sc = None
                    provenance[field] = 'OPTIONAL_OMITTED_CSC_VF_ASSUMPTION_NOT_VALIDATED'
                else:
                    provenance[field] = 'PDF_TABLE_3_SINGLE_MATRIX'
                _set_by_field(values, schema, field, sc)
        conversion_errors = []
        for col, value in list(values.items()):
            field = schema.headers[col]
            try:
                if field.startswith('Data '):
                    values[col] = _date_value(value)
                elif col in schema.field_domains:
                    values[col] = schema.code_lists.resolve(schema.field_domains[col], value)
                elif text(value) and any(r['TYPE'] in {'whole','decimal'} for r in schema.numeric_constraints.get(col, [])):
                    number = float(value)
                    if not math.isfinite(number):
                        raise ValueError(f'{field}: numero non finito')
                    if any(r['TYPE']=='whole' for r in schema.numeric_constraints[col]) and number != int(number):
                        raise ValueError(f'{field}: il menu di convalida richiede un intero, ricevuto {value!r}')
                    values[col] = int(number) if any(r['TYPE']=='whole' for r in schema.numeric_constraints[col]) else number
            except ValueError as exc:
                conversion_errors.append(str(exc))
                values[col] = None
        # U/V/W contengono formule originali. Qui si forniscono soltanto i risultati cache.
        for field in ['Latitudine decimale oppure Y Metrica', 'Longitudine decimale oppure X Metrica', 'Sistema di riferimento']:
            values[schema.col(field, 1)] = values.get(schema.col(field))
        check = validate_required_fields(values, schema)
        proposed = dict(values)
        if 'subject_type_numeric_legend' in pending:
            _set_by_field(proposed, schema, 'Tipo soggetto', subject['SUBJECT_TYPE_PROPOSED_LABEL'])
        if mapped.get('MAPPING_CASE') == 3 and mapped['MAPPING_STATUS'] == 'ASSUMPTION_REQUIRES_VALIDATION':
            pscp, pscc = mapped['MOSAICO_SCP_PROPOSED_CODE'], mapped['MOSAICO_SCC_PROPOSED_CODE']
            if pscp:
                _set_by_field(proposed, schema, 'Stato corrente del procedimento', schema.code_lists.resolve('D_STATO_PROC', pscp))
                _set_by_field(proposed, schema, 'Gruppo Stato', schema.code_lists.groups.get(('D_STATO_PROC', pscp)))
            if pscc:
                _set_by_field(proposed, schema, 'Stato corrente della contaminazione', schema.code_lists.resolve('D_STATO_CONT', pscc))
        proposed_check = validate_required_fields(proposed, schema)
        template_errors = conversion_errors + _validate_template_values(values, schema, comuni, output_crs)
        proposed_errors = conversion_errors + _validate_template_values(proposed, schema, comuni, output_crs)
        geometry_issues = []
        unique = row.get('MATCH_STATUS') == 'UNIQUE'
        geometry_validated = text(row.get('KML_ID')) in config.policy.validated_geometry_ids
        if not unique or not row.get('ID_AREA'):
            geometry_issues.append('NO_UNIQUE_KML_ID_ASSOCIATION')
        if not row.get('GEOMETRY_ACCEPTED') and not (unique and geometry_validated):
            geometry_issues.append('GEOMETRY_METHOD_NOT_ACCEPTED')
        if row.get('INCOMPLETE_GROUP'):
            geometry_issues.append('INCOMPLETE_GROUP_WITH_REJECTED_FEATURES')
        geom = row.get('geometry')
        if geom is None or geom.is_empty or not geom.is_valid or geom.geom_type not in {'Polygon', 'MultiPolygon'}:
            geometry_issues.append('INVALID_OR_EMPTY_FINAL_GEOMETRY')
        if config.policy.block_repaired_output and row.get('HAS_REPAIRED_FEATURES') and not geometry_validated:
            geometry_issues.append('REPAIRED_GEOMETRY_REQUIRES_VALIDATION')
        precision = max(float(row.get(c) or 0) if pd.notna(row.get(c)) else 0
                        for c in ['PRECISION_GRID_M', 'DISSOLVE_GRID_M', 'UNION_GRID_M'])
        if config.policy.block_precision_fallback_output and precision > 0 and not geometry_validated:
            geometry_issues.append('PRECISION_FALLBACK_REQUIRES_VALIDATION')
        metadata_issues = []
        if config.policy.block_kml_name_conflict and row.get('KML_NAME_CONFLICT_WITHIN_ID'):
            metadata_issues.append('KML_NAME_CONFLICT_WITHIN_ID')
        if conflicts:
            metadata_issues.append('CONFLICTING_ATTRIBUTES_WITHIN_GROUP')
        if row['PERIM_FIELD_ERRORS']:
            metadata_issues.append('INVALID_PERIMETER_FIELDS')
        if row.get('MUNICIPALITY_REQUIRES_REVIEW'):
            primary_field = 'Codice Comune Principale'
            primary_confirmed = provenance.get(primary_field, '').startswith('RECORD_OVERRIDE:')
            if config.comuni.primary_for_multiple == 'dominant_overlap':
                multiple_field = 'Sito che interessa più comuni'
                secondary_fields = ('Codice primo Comune secondario', 'Codice secondo Comune secondario')
                main_code = text(values.get(schema.col(primary_field)))
                secondary_codes = [text(values.get(schema.col(f))) for f in secondary_fields]
                secondary_codes = [v for v in secondary_codes if v]
                multiple = values.get(schema.col(multiple_field))
                single_confirmed = (multiple == 'NO' and not secondary_codes
                                    and provenance.get(multiple_field, '').startswith('RECORD_OVERRIDE:'))
                secondaries_confirmed = (multiple == 'SI' and bool(secondary_codes)
                    and provenance.get(secondary_fields[0], '').startswith('RECORD_OVERRIDE:')
                    and set(secondary_codes) <= comuni
                    and len(set([main_code, *secondary_codes])) == 1 + len(secondary_codes))
                primary_review = bool(row.get('MUNICIPALITY_PRIMARY_REQUIRES_REVIEW'))
                secondary_review = bool(row.get('MUNICIPALITY_SECONDARIES_REQUIRE_REVIEW'))
                if primary_confirmed and main_code in comuni:
                    primary_review = False
                if single_confirmed or secondaries_confirmed:
                    secondary_review = False
                if primary_review:
                    metadata_issues.append('MUNICIPALITY_REQUIRES_REVIEW')
                if secondary_review:
                    metadata_issues.append('MUNICIPALITY_SECONDARIES_REQUIRE_REVIEW')
                if override:
                    row.update(MUNICIPALITY_PRIMARY_REQUIRES_REVIEW=primary_review,
                        MUNICIPALITY_SECONDARIES_REQUIRE_REVIEW=secondary_review,
                        MUNICIPALITY_REQUIRES_REVIEW=primary_review or secondary_review)
                    if not primary_review and main_code in comuni:
                        row['MUNICIPALITY_MAIN_CODE'] = main_code
                    if not secondary_review:
                        row['MUNICIPALITY_SECONDARY_CODES'] = secondary_codes
                    if not (primary_review or secondary_review):
                        row['MUNICIPALITY_STATUS'] = 'MUNICIPALITY_ASSIGNMENT_CONFIRMED'
            elif not primary_confirmed:
                metadata_issues.append('MUNICIPALITY_REQUIRES_REVIEW')
        geometry_ready = not geometry_issues
        mapping_ready = bool(mapped['MASE_MAPPING_READY'])
        validation_proposal_cols = {schema.col('Tipo soggetto')} if 'subject_type_numeric_legend' in pending else set()
        missing_non_mapping = [c for c in check['MISSING_REQUIRED_COLUMNS'] if c not in mapping_field_cols | validation_proposal_cols]
        blocking = []
        if not geometry_ready:
            blocking.append('BLOCKED_GEOMETRY')
        if not check['REQUIRED_FIELDS_COMPLETE']:
            blocking.append('BLOCKED_MISSING_REQUIRED_FIELD')
        if not mapping_ready:
            blocking.append('BLOCKED_MAPPING')
        if template_errors or metadata_issues:
            blocking.append('BLOCKED_TEMPLATE_OR_METADATA_VALIDATION')
        if pending:
            blocking.append('BLOCKED_PENDING_VALIDATION')
        pending_mapping = mapped['MAPPING_STATUS'] == 'ASSUMPTION_REQUIRES_VALIDATION'
        all_after_validation = (geometry_ready and proposed_check['REQUIRED_FIELDS_COMPLETE'] and
            not proposed_errors and not metadata_issues and not mapped.get('MAPPING_REFERENCE_REQUIRES_REVIEW') and
            (mapping_ready or pending_mapping))
        if missing_non_mapping:
            readiness = 'BLOCKED_MISSING_REQUIRED_FIELD'
        elif not geometry_ready:
            readiness = 'BLOCKED_GEOMETRY'
        elif not mapping_ready and not pending_mapping:
            readiness = 'BLOCKED_MAPPING'
        elif template_errors and not ((pending_mapping or 'subject_type_numeric_legend' in pending) and not proposed_errors):
            readiness = 'BLOCKED_TEMPLATE_OR_METADATA_VALIDATION'
        elif metadata_issues:
            readiness = 'BLOCKED_TEMPLATE_OR_METADATA_VALIDATION'
        elif all_after_validation and (pending_mapping or pending):
            readiness = 'READY_AFTER_VALIDATION'
        elif not check['REQUIRED_FIELDS_COMPLETE']:
            readiness = 'BLOCKED_MISSING_REQUIRED_FIELD'
        elif mapped['MAPPING_GENERIC']:
            readiness = 'READY_WITH_DOCUMENTED_GENERIC_MAPPING'
        else:
            readiness = 'READY_STRICT'
        ready = readiness in {'READY_STRICT', 'READY_WITH_DOCUMENTED_GENERIC_MAPPING'}
        if ready and not (geometry_ready and mapping_ready and check['REQUIRED_FIELDS_COMPLETE'] and not template_errors and not metadata_issues and not pending):
            raise AssertionError('Classificazione pronta incoerente con i gate di completezza')
        row.update(check, GEOMETRY_READY=geometry_ready, GEOMETRY_BLOCKING_REASONS=geometry_issues,
            TEMPLATE_DEFAULTS_USED=[field for field, source in provenance.items() if source.startswith('EXPLICIT_USER_DEFAULT:')],
            METADATA_BLOCKING_REASONS=metadata_issues, ATTRIBUTE_CONFLICTS=conflicts,
            SIN_INFO_REQUIRES_REVIEW=defaults['SIN_INFO_REQUIRES_REVIEW'],
            SIN_INFO_REVIEW_RESOLVED=not sin_pending,
            SIN_INFO_BLOCKS_EXPORT=bool(config.policy.sin_defaults_require_validation and sin_pending),
            SIN_INFO_REVIEW_ITEMS=sin_pending,
            SIN_INFO_POLICY='REQUIRE_VALIDATION' if config.policy.sin_defaults_require_validation else 'ACCEPT_DOCUMENTED_DEFAULTS',
            PENDING_ASSUMPTIONS=pending, REQUIRED_FIELDS_COMPLETE_AFTER_VALIDATION=proposed_check['REQUIRED_FIELDS_COMPLETE'],
            TEMPLATE_VALIDATION_ERRORS=template_errors, PROPOSED_TEMPLATE_VALIDATION_ERRORS=proposed_errors,
            READINESS_LEVEL=readiness, READY_FOR_MOSAICO=ready, BLOCKING_REASONS=blocking,
            TEMPLATE_VALUES=values, TEMPLATE_PROPOSED_VALUES=proposed, TEMPLATE_FIELD_PROVENANCE=provenance,
            OUTPUT_CRS=output_crs.to_string(), TIPO_PERIM_ASSUMPTION='AMM: assunzione preliminare PDF Tabella 2' if config.policy.tipo_perimetrazione == 'AMM' else 'EXPLICIT_CONFIG',
            OUTPUT_SELECTED=ready and (config.policy.export_generic or readiness == 'READY_STRICT'))
        result.append(row)
        if row['OUTPUT_SELECTED']:
            exported_rows.append(values)
    return gpd.GeoDataFrame(result, geometry='geometry', crs=groups.crs), exported_rows


def build_mosaico_perimetrazione(procedimenti: gpd.GeoDataFrame, config: Config,
                                 output_crs: CRS, lists: CodeLists) -> gpd.GeoDataFrame:
    if config.policy.tipo_perimetrazione not in lists.lists['D_TIPO_PERIM']:
        raise ValueError('TIPO_PERIM non appartiene alla code list')
    selected = procedimenti[procedimenti.OUTPUT_SELECTED].to_crs(output_crs)
    result = gpd.GeoDataFrame({'COD_REG': selected.ID_AREA.astype(str),
        'TIPO_PERIM': selected['PERIM_TIPO'],
        'DATA_AGG': pd.to_datetime(selected['PERIM_DATA_AGG']), 'geometry': selected.geometry},
        geometry='geometry', crs=output_crs)
    return result.reset_index(drop=True)
