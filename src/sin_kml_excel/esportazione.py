"""Esporta risultati leggibili e verifica i file riletti, inclusi gli shapefile vuoti."""
from collections import Counter
from datetime import datetime
from pathlib import Path
import json
import re
import geopandas as gpd
import pandas as pd
import pyogrio
import fiona
from mosaico_sin.utils import json_value, sha256, text
from mosaico_sin.xlsx_io import XlsxArchive, excel_date, write_mosaico_template, write_audit_workbook, col_label
from .riepilogo import (COLONNE_DETTAGLIO, ESITO_REVISIONE_COMUNI, ESITI_REVISIONE_COMUNI,
                        SCHEDA_COMUNI, SCHEDA_DETTAGLIO, SCHEDA_ESITI, tabelle_esiti)


SCHEDA_INTERSEZIONI = 'Intersezioni comuni'
COLONNE_COMUNI = ('SIN', 'ID', 'Nome area', 'Esito comune', 'Motivo', ESITO_REVISIONE_COMUNI,
                  'Copertura %', 'Superficie scoperta m²',
                  'Comune principale', 'Quota comune principale %', 'Comuni secondari', 'Candidati secondari',
                  'Comuni sopra soglia', 'Principale da rivedere',
                  'Secondari da rivedere', 'Mapping riuscito', 'Esportabile')
COLONNE_INTERSEZIONI = ('SIN', 'ID', 'Codice ISTAT', 'Comune', 'Superficie intersecata m²',
                        'Quota area %', 'Esito intersezione', 'Confine riparato')
MOTIVI_COMUNI = {
    'NO_UNIQUE_FINAL_PERIMETER': 'Geometria non utilizzabile',
    'OUTSIDE_MUNICIPAL_BOUNDARIES': 'Nessuna intersezione con i comuni',
    'INTERSECTIONS_BELOW_MIN_AREA': 'Intersezione sotto soglia',
    'BOUNDARY_CONTACT_ONLY': 'Contatto solo sul bordo',
    'OVERLAPPING_MUNICIPAL_BOUNDARIES': 'Sovrapposizione tra confini comunali',
    'PARTIALLY_COVERED_BY_MUNICIPAL_BOUNDARIES': 'Copertura parziale',
    'UNIQUE_FULL_COVERAGE': 'Comune unico con copertura completa',
    'UNIQUE_COVERAGE_WITHIN_TOLERANCE': 'Comune unico con copertura entro la tolleranza',
    'UNIQUE_PARTIAL_COVERAGE_ASSIGNED': 'Comune unico assegnato con copertura parziale',
    'MULTIPLE_MUNICIPALITIES_REQUIRES_PRIMARY_RULE': 'Più comuni, assegnazione sospesa',
    'MULTIPLE_DOMINANT_PRIMARY_SECONDARIES_TO_REVIEW': 'Comune principale assegnato, secondari da verificare',
    'MUNICIPALITY_ASSIGNMENT_CONFIRMED': 'Assegnazione confermata tramite integrazione',
    'MULTIPLE_MUNICIPALITIES_TIED_AREA': 'Più comuni con superfici equivalenti',
    'MORE_SECONDARIES_THAN_TEMPLATE_COLUMNS': 'Secondari oltre la capienza del template',
    'MULTIPLE_LARGEST_OVERLAP_EXPLICIT_POLICY': 'Principale assegnato per maggiore superficie',
    'NOT_CONFIGURED': 'Confini comunali non configurati',
}


def tabelle_comuni(r):
    excel = {row['ID']: row for row in r['excel'].to_dict('records') if row['COLLEGAMENTO_UNIVOCO']}
    aree, intersezioni = [], []
    for row in r['esiti_comuni']:
        sin, identifier = r['sin'], row['ID_AREA']
        status = row['MUNICIPALITY_STATUS']
        motivo = MOTIVI_COMUNI[status]
        if row['MUNICIPALITY_BOUNDARY_REPAIRED']:
            motivo += ' / confine comunale riparato da verificare'
        ex = excel[identifier]
        principale = row['MUNICIPALITY_MAIN_CODE']
        candidati = row['MUNICIPALITY_CANDIDATES']
        quota_principale = next((h['PCT_PERIMETER'] for h in candidati if h['CODE'] == principale), None)
        review_principale = row['MUNICIPALITY_PRIMARY_REQUIRES_REVIEW']
        review_secondari = row['MUNICIPALITY_SECONDARIES_REQUIRE_REVIEW']
        revisione = ESITI_REVISIONE_COMUNI[review_principale, review_secondari] if row['GEOMETRY_ACCEPTED'] else None
        secondari_da_rivedere = ', '.join(h['CODE'] for h in candidati if h['CODE'] != principale) if principale and review_secondari else ''
        aree.append(dict(zip(COLONNE_COMUNI, (sin, identifier, row['NOME_AREA_KML'], status, motivo, revisione,
            row['MUNICIPALITY_COVERED_PCT'], row['MUNICIPALITY_UNCOVERED_M2'], principale, quota_principale,
            ', '.join(row['MUNICIPALITY_SECONDARY_CODES']), secondari_da_rivedere, row['N_MUNICIPALITIES'],
            review_principale, review_secondari, ex['MASE_MAPPING_READY'], ex['ESPORTABILE']))))
        for hit in row['MUNICIPALITY_INTERSECTIONS']:
            esito = ('Sopra soglia' if hit['ABOVE_MIN_AREA'] else
                     'Sotto soglia' if hit['INTERSECTION_M2'] > 0 else 'Contatto sul bordo')
            intersezioni.append(dict(zip(COLONNE_INTERSEZIONI, (sin, identifier, hit['CODE'], hit['NAME'],
                hit['INTERSECTION_M2'], hit['PCT_PERIMETER'], esito, hit['BOUNDARY_REPAIRED']))))
    return {SCHEDA_COMUNI: aree, SCHEDA_INTERSEZIONI: intersezioni}


def slug(s):
    import unicodedata
    s = ''.join(c for c in unicodedata.normalize('NFKD', s) if not unicodedata.combining(c))
    return re.sub(r'[^A-Za-z0-9]+', '_', s).strip('_')


def pulisci(records):
    return [{k: json_value(v) for k, v in r.items() if k != 'geometry'} for r in records]


def scrivi_csv(path, records, columns=None):
    if not records and columns is None:
        columns = ['Nessun record']
    df = pd.DataFrame(pulisci(records), columns=columns)
    for c in df:
        df[c] = df[c].map(lambda v: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
    df.to_csv(path, sep=';', index=False, encoding='utf-8-sig')


def tabella(records, columns):
    return [{c: r.get(c) for c in columns} for r in records]


def tabelle_audit(r):
    s, ex, kml, proc = r['riepilogo'], r['excel'], r['kml'], r['procedimenti']
    specs = [
        ('Aree KML', 'AREE_KML', 'AREE_KML'), ('Righe Excel', 'RIGHE_EXCEL', 'RIGHE_EXCEL'),
        ('Aree con riga Excel', 'AREE_CON_RIGA_EXCEL', 'AREE_KML'),
        ('Aree senza riga Excel', 'AREE_SENZA_RIGA_EXCEL', 'AREE_KML'),
        ('Righe con area KML', 'RIGHE_CON_AREA_KML', 'RIGHE_EXCEL'),
        ('Righe senza area KML', 'RIGHE_SENZA_AREA_KML', 'RIGHE_EXCEL'),
        ('Aree collegate univoche', 'AREE_COLLEGATE_UNIVOCHE', 'AREE_KML'),
        ('Righe con almeno un ITER', 'RIGHE_CON_ALMENO_UN_ITER', 'RIGHE_EXCEL'),
        ('Righe con entrambi gli ITER', 'RIGHE_CON_ENTRAMBI_ITER', 'RIGHE_EXCEL'),
        ('Righe con solo Iter generico', 'RIGHE_CON_SOLO_ITER_GENERICO', 'RIGHE_EXCEL'),
        ('Aree collegate con ITER', 'AREE_COLLEGATE_CON_ITER', 'AREE_KML'),
        ('Aree collegate con ITER mappabili', 'AREE_COLLEGATE_CON_ITER_MAPPABILI', 'AREE_COLLEGATE_CON_ITER'),
        ('Aree collegate con ITER non mappabili', 'AREE_COLLEGATE_CON_ITER_NON_MAPPABILI', 'AREE_COLLEGATE_CON_ITER'),
        ('Righe collegate con ITER', 'RIGHE_COLLEGATE_CON_ITER', 'RIGHE_EXCEL'),
        ('Collegate con ITER mappabili', 'RIGHE_COLLEGATE_CON_ITER_MAPPABILI', 'RIGHE_COLLEGATE_CON_ITER'),
        ('Collegate con ITER non mappabili', 'RIGHE_COLLEGATE_CON_ITER_NON_MAPPABILI', 'RIGHE_COLLEGATE_CON_ITER'),
        ('Record esportabili MOSAICO', 'ESPORTABILI_MOSAICO', 'AREE_KML'),
        ('Geometrie controllate', 'GEOMETRIE_CONTROLLATE', 'AREE_COLLEGATE_UNIVOCHE'),
        ('Geometrie da riparare', 'GEOMETRIE_DA_RIPARARE', 'GEOMETRIE_CONTROLLATE'),
        ('Geometrie riparate', 'GEOMETRIE_RIPARATE', 'GEOMETRIE_DA_RIPARARE'),
        ('Riparazioni non riuscite', 'GEOMETRIE_RIPARAZIONE_NON_RIUSCITA', 'GEOMETRIE_DA_RIPARARE')]
    specs += [
        ('Aree con comuni valutati', 'AREE_COMUNI_VALUTATI', 'GEOMETRIE_CONTROLLATE'),
        ('Aree con comune principale da rivedere', 'AREE_COMUNE_PRINCIPALE_DA_RIVEDERE', 'AREE_COMUNI_VALUTATI'),
        ('Aree con comuni secondari da rivedere', 'AREE_COMUNI_SECONDARI_DA_RIVEDERE', 'AREE_COMUNI_VALUTATI')]
    summary = [{'Indicatore': label, 'N': s[key], 'Denominatore': s[den],
        'Percentuale': s[key] / s[den] if s[den] else None, 'Base percentuale': den} for label, key, den in specs]
    ecols = ['DATASET', 'RIGA_EXCEL', 'ID', 'NOME_EXCEL', 'N_AREE_KML', 'ESITO_ID',
        'Iter Suolo', 'Iter Terra', 'Iter Acqua', 'Iter Falda', 'Iter', 'ITER_SUOLO', 'ITER_FALDA',
        'ITER_ALMENO_UNO', 'ITER_ENTRAMBI', 'CONFLITTO_ITER', 'PUB_PRIV', 'MAPPING_CASE',
        'MASE_MAPPING_READY', 'MOSAICO_SCP_CODE', 'MOSAICO_SCC_CODE', 'MOTIVO_MAPPING',
        'GEOMETRIA_CONTROLLATA', 'GEOMETRIA_VALIDA', 'GEOMETRIA_PRONTA', 'GEOMETRIA_DA_RIPARARE', 'GEOMETRIA_RIPARATA',
        'ESITO_COMUNE', 'CAMPI_OBBLIGATORI_MANCANTI', 'ERRORI_TEMPLATE',
        'ESPORTABILE', 'PRIMO_MOTIVO_ESCLUSIONE']
    kcols = ['DATASET', 'PLACEMARK', 'ID', 'NOME_KML', 'N_RIGHE_EXCEL', 'ESITO_ID',
        'COLLEGATA_CON_ITER', 'MAPPABILE', 'ESPORTABILE', 'PRIMO_MOTIVO_ESCLUSIONE', 'PROVENIENZA_KML',
        'GEOMETRIA_CONTROLLATA', 'GEOMETRIA_VALIDA', 'GEOMETRIA_DA_RIPARARE', 'GEOMETRIA_RIPARATA',
        'ERRORE_GEOMETRIA', 'RIPARAZIONI_GEOMETRIA']
    pairs = []
    eligible = ex[ex.COLLEGATA & ex.ITER_ALMENO_UNO]
    for keys, group in eligible.groupby(['ITER_SUOLO', 'ITER_FALDA', 'MOTIVO_MAPPING'], dropna=False, sort=True):
        row = group.iloc[0]
        pairs.append({'ITER suolo': keys[0], 'ITER falda': keys[1], 'Caso': row.MAPPING_CASE,
            'Mappabile': bool(row.MASE_MAPPING_READY), 'SCP': row.MOSAICO_SCP_CODE, 'SCC': row.MOSAICO_SCC_CODE,
            'N righe collegate': len(group), 'Motivo': keys[2], 'Pagina riferimento': row.get('MAPPING_SOURCE_PAGE'),
            'Nota riferimento': row.get('MAPPING_NOTE')})
    checks = []
    for row in proc.to_dict('records'):
        checks.append({'ID': row['ID_AREA'], 'Geometria pronta': row['GEOMETRY_READY'],
            'Geometria da riparare': row['GEOMETRY_REPAIRED'], 'Geometria riparata': row['HAS_REPAIRED_FEATURES'],
            'Riparazioni geometria': row['RIPARAZIONI_GEOMETRIA'], 'Blocchi geometria': row['GEOMETRY_BLOCKING_REASONS'],
            'Errore geometria': row.get('ERRORE_GEOMETRIA'), 'Mapping pronto': row['MASE_MAPPING_READY'],
            'Comune': row.get('MUNICIPALITY_MAIN_CODE'), 'Esito Comune': row.get('MUNICIPALITY_STATUS'),
            'Comuni intersecati': row.get('MUNICIPALITY_INTERSECTIONS'),
            'Campi mancanti': row['MISSING_REQUIRED_FIELDS'], 'Errori template': row['TEMPLATE_VALIDATION_ERRORS'],
            'Blocchi metadati': row['METADATA_BLOCKING_REASONS'], 'Assunzioni pendenti': row['PENDING_ASSUMPTIONS'],
            'Default adottati': row['TEMPLATE_DEFAULTS_USED'], 'Note SIN da verificare': row['SIN_INFO_REVIEW_ITEMS'],
            'Esportato': row['OUTPUT_SELECTED']})
    return {'Sintesi': summary, **tabelle_esiti(r['sin'], ex), 'Aree KML': tabella(kml.to_dict('records'), kcols),
        'Righe Excel': tabella(ex.to_dict('records'), ecols), 'Coppie ITER': pairs, 'Controlli MOSAICO': checks,
        **tabelle_comuni(r)}


def esporta_vettori(r, folder):
    rows = r['procedimenti']
    selected = rows[rows.OUTPUT_SELECTED.eq(True)].to_crs(r['crs_output']) if 'OUTPUT_SELECTED' in rows else rows.to_crs(r['crs_output'])
    vectors = gpd.GeoDataFrame({'COD_REG': pd.Series(selected.get('ID_AREA', []), dtype='str').reset_index(drop=True),
        'TIPO_PERIM': pd.Series(selected.get('PERIM_TIPO', []), dtype='str').reset_index(drop=True),
        'DATA_AGG': pd.to_datetime(pd.Series(selected.get('PERIM_DATA_AGG', []))).reset_index(drop=True),
        'geometry': selected.geometry.reset_index(drop=True)}, geometry='geometry', crs=r['crs_output'])
    shp_dir = folder / 'shapefile_mosaico'
    shp_dir.mkdir(parents=True)
    # Il driver supporta un layer vuoto con schema esplicito: anche i SIN con zero esportabili hanno i 5 file.
    pyogrio.write_dataframe(vectors, folder / 'perimetrazioni_mosaico.gpkg', layer='perimetrazione', driver='GPKG', geometry_type='MultiPolygon', promote_to_multi=True)
    shape = vectors.copy()
    shape['DATA_AGG'] = shape.DATA_AGG.dt.date.where(shape.DATA_AGG.notna(), None)
    shape_path = shp_dir / 'perimetrazione.shp'
    shape.to_file(shape_path, driver='ESRI Shapefile', engine='fiona',
        encoding='UTF-8', index=False, schema={'geometry': 'Polygon', 'properties':
        {'COD_REG': 'str:50', 'TIPO_PERIM': 'str:3', 'DATA_AGG': 'date'}})
    read = gpd.read_file(shape_path)
    with fiona.open(shape_path) as source:
        if source.schema['properties'].get('DATA_AGG') != 'date':
            raise ValueError(f'{shape_path}: il campo DATA_AGG non è di tipo data')
    expected = [text(x) for x in vectors.COD_REG]
    if read.COD_REG.map(text).tolist() != expected or read.crs != vectors.crs:
        raise ValueError(f'{shape_path}: ID o CRS alterati')
    if read.TIPO_PERIM.map(text).tolist() != vectors.TIPO_PERIM.map(text).tolist():
        raise ValueError(f'{shape_path}: valori TIPO_PERIM alterati')
    actual_dates = pd.to_datetime(read.DATA_AGG).dt.strftime('%Y-%m-%d').fillna('').tolist()
    expected_dates = vectors.DATA_AGG.dt.strftime('%Y-%m-%d').fillna('').tolist()
    if actual_dates != expected_dates:
        raise ValueError(f'{shape_path}: date DATA_AGG alterate')
    if len(read) and (not read.geometry.is_valid.all() or read.geometry.is_empty.any() or not read.geometry.geom_equals(vectors.geometry).all()):
        raise ValueError(f'{shape_path}: geometrie alterate')
    gpkg_path = folder / 'perimetrazioni_mosaico.gpkg'
    again = gpd.read_file(gpkg_path)
    if again.COD_REG.map(text).tolist() != expected or again.crs != vectors.crs:
        raise ValueError(f'{gpkg_path}: ID o CRS alterati')
    if len(again) and not again.geometry.geom_equals(vectors.geometry).all():
        raise ValueError(f'{gpkg_path}: geometrie alterate')
    return expected


def report_sin(r, tables):
    s = r['riepilogo']
    out = [r['sin'], '=' * len(r['sin']), '',
        'Geometrie dai KML. Attributi e codici ITER dagli Excel. Collegamento per ID nel SIN.', '']
    if len(r['specs']) > 1:
        out += ['Brescia: i due dataset sono conteggiati separatamente e riuniti nello stesso SIN.', '']
    if s['NOTE']:
        out += ['PROVENIENZA: ' + s['NOTE'], '']
    for row in tables['Sintesi']:
        p = f"{100 * row['Percentuale']:.1f}%" if row['Percentuale'] is not None else 'n.a.'
        out.append(f"{row['Indicatore']}: {row['N']} / {row['Denominatore']} ({p}; base {row['Base percentuale']})")
    out += ['', 'ESITI ITER E CARICAMENTO sulle righe Excel, con un solo primo motivo per riga.']
    for key, n in tables[SCHEDA_ESITI][0].items():
        if key != 'SIN' and n != '':
            out.append(f'  {key}: {n}')
    out += ['', 'MOTIVI DEL MAPPING sulle righe Excel collegate con almeno un ITER']
    for key, n in r['excel'].loc[r['excel'].COLLEGATA & r['excel'].ITER_ALMENO_UNO, 'MOTIVO_MAPPING'].value_counts().items():
        out.append(f'  {n}: {key}')
    out += ['', 'PRIMO MOTIVO DI ESCLUSIONE sulle righe Excel. Motivi mutuamente esclusivi.']
    for key, n in r['excel']['PRIMO_MOTIVO_ESCLUSIONE'].value_counts().items():
        out.append(f'  {n}: {key}')
    out += ['', 'TUTTI I CAMPI OBBLIGATORI MANCANTI tra i record con mapping riuscito']
    missing = Counter()
    for p in r['procedimenti'].to_dict('records'):
        if p['MASE_MAPPING_READY']:
            missing.update(p['MISSING_REQUIRED_FIELDS'])
    for key, n in missing.most_common():
        out.append(f'  {n}: {key}')
    if not missing:
        out.append('  Nessuno nei record esaminati.')
    out += ['', f"Il template e lo shapefile contengono gli stessi {s['ESPORTABILI_MOSAICO']} ID."]
    if not s['ESPORTABILI_MOSAICO']:
        out += ['Zero righe significa che nessun record ha superato tutti i controlli; il template resta vuoto.']
    out += [
        'Questi file sono predisposti localmente. Non è stato eseguito alcun caricamento su MOSAICO.',
        'I dettagli di tutti i blocchi sono in Riepilogo_SIN.xlsx e nelle tabelle CSV.', '']
    return '\n'.join(out)


def prepara_output(r, folder, backend='native'):
    folder.mkdir(parents=True, exist_ok=False)
    (folder / 'STATO.txt').write_text('IN CORSO\n', encoding='utf-8')
    csv_dir = folder / 'csv'
    csv_dir.mkdir()
    tables = tabelle_audit(r)
    schemas = {SCHEDA_DETTAGLIO: COLONNE_DETTAGLIO, SCHEDA_COMUNI: COLONNE_COMUNI,
               SCHEDA_INTERSEZIONI: COLONNE_INTERSEZIONI}
    for sheet, records in tables.items():
        scrivi_csv(csv_dir / (slug(sheet) + '.csv'), records, columns=schemas.get(sheet))
    scrivi_csv(csv_dir / 'Excel_completo.csv', r['excel'].to_dict('records'), columns=r['excel'].columns.tolist())
    trace, candidate_values = [], []
    for row in r['procedimenti'].to_dict('records'):
        values = row['TEMPLATE_VALUES']
        candidate_values.append({'ID': row['ID_AREA'], 'ESPORTATO': row['OUTPUT_SELECTED'],
            **{f'{c} - {r["schema"].headers[c]}': v for c, v in values.items()}})
        for field, source in row['TEMPLATE_FIELD_PROVENANCE'].items():
            trace.append({'ID': row['ID_AREA'], 'Campo MOSAICO': field,
                'Valore': values.get(r['schema'].col(field)), 'Fonte': source})
    scrivi_csv(csv_dir / 'Valori_candidati_template.csv', candidate_values)
    scrivi_csv(csv_dir / 'Tracciabilita_campi.csv', trace)
    expected_ids = esporta_vettori(r, folder)
    (folder / 'REPORT_SIN.txt').write_text(report_sin(r, tables), encoding='utf-8')
    (folder / 'fonti_e_impostazioni.json').write_text(json.dumps(json_value({
        'DATASET': r['specs'], 'DATI_SIN_DA_TABELLA': r['defaults'],
        'POLITICHE': r['config'].to_dict()}), ensure_ascii=False, indent=2), encoding='utf-8')
    # Il backend nativo mantiene il progetto eseguibile in Python senza componenti proprietari.
    # Nella preparazione allegata si usa anche l'authoring JS e il ponte conservativo di excel_bridge.py.
    if backend == 'native':
        temporary_template = folder / 'mosaico_in_scrittura.tmp.xlsx'
        write_mosaico_template(r['config'].template, temporary_template, r['righe_template'], r['schema'])
        temporary_template.replace(folder / 'MOSAICO_compilato.xlsx')
        empty_schemas = {**schemas, 'Aree KML': ['ID', 'NOME_KML'],
            'Coppie ITER': ['ITER suolo', 'ITER falda', 'N righe collegate', 'Motivo'], 'Controlli MOSAICO': ['ID', 'Esportato']}
        write_audit_workbook(folder / 'Riepilogo_SIN.xlsx', tables,
            schemas={k: v for k, v in empty_schemas.items() if not tables[k]})
    job = {'sin': r['sin'], 'folder': str(folder), 'sheets': pulisci_job(tables),
        'template': str(r['config'].template), 'template_rows': json_value(r['righe_template']),
        'template_start': r['schema'].start_row, 'expected_ids': expected_ids,
        'summary': r['riepilogo']}
    (folder / 'dati_esportazione.json').write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding='utf-8')
    return job


def pulisci_job(tables):
    result = {}
    for name, records in tables.items():
        clean = pulisci(records)
        result[name] = [{k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in r.items()} for r in clean]
    return result


def verifica_excel(job, schema):
    path = Path(job['folder']) / 'MOSAICO_compilato.xlsx'
    a = XlsxArchive(path)
    all_rows = a.rows('PROCEDIMENTO')
    col = schema.col('Codice del procedimento')
    ids = [text(row[col]) for n, row in sorted(all_rows.items()) if n >= schema.start_row and text(row.get(col))]
    if ids != job['expected_ids']:
        raise ValueError(f'{path}: ID template diversi dallo shapefile')
    for index, expected in enumerate(job['template_rows']):
        row_number = schema.start_row + index
        actual = all_rows[row_number]
        for c, v in expected.items():
            if not text(v):
                continue
            av = actual.get(c)
            try:
                if schema.headers[c].startswith('Data '):
                    same = str(excel_date(av, a.date1904).date()) == str(v)[:10]
                elif isinstance(v, (int, float)) and not isinstance(v, bool):
                    same = abs(float(av) - v) <= 1e-7
                else:
                    same = text(av) == text(v)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f'{path}, cella {c}{row_number}: valore illeggibile {av!r}') from exc
            if not same:
                raise ValueError(f'{path}, cella {c}{row_number}: atteso {v!r}, trovato {av!r}')
    original = schema.archive
    if set(original.parts) != set(a.parts):
        raise ValueError(f'{path}: struttura del template modificata')
    changed = [n for n in original.parts if n != original.sheet_paths['PROCEDIMENTO']
               and original.parts[n] != a.parts[n]]
    if changed:
        raise ValueError(f'{path}: parti modificate fuori dal foglio PROCEDIMENTO: {changed}')
    # Tutte le formule e tutte le convalide della scheda sono protette dal writer originale.
    return {'ID_EXCEL_SHP_COINCIDENTI': True, 'N_ESPORTATI': len(ids), 'ALTRE_PARTI_TEMPLATE_INALTERATE': True}
