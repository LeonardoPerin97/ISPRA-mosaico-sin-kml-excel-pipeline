"""Conteggi, mapping e preparazione del template. Nessuna ricerca di coincidenza geometrica."""
from pathlib import Path
from collections import defaultdict
import json
import geopandas as gpd
import pandas as pd
from mosaico_sin.config import Config, MunicipalityConfig, PolicyConfig
from mosaico_sin.geometry import reproject_prepared_geometries, validate_and_prepare_geometries
from mosaico_sin.mapping import MappingReference, map_mase_pair_to_mosaico
from mosaico_sin.procedimento import build_mosaico_procedimento_table, select_output_crs
from mosaico_sin.sin_defaults import read_sin_defaults
from mosaico_sin.xlsx_io import TemplateSchema, XlsxArchive
from mosaico_sin.utils import text
from .lettura import leggi_excel, leggi_kml, collega


def carica_progetto(root):
    root = Path(root).resolve()
    settings = json.loads((root / 'configs/impostazioni.json').read_text(encoding='utf-8'))
    datasets = json.loads((root / 'configs/datasets.json').read_text(encoding='utf-8'))
    schema = TemplateSchema(XlsxArchive(root / settings['template']))
    return root, settings, datasets, schema, MappingReference.read()


def crea_config(root, settings, sin, output, kml):
    return Config(sin=sin, vettore_principale=kml, kml_aree=kml,
        tabella_sin=root / settings['tabella_sin'], template=root / settings['template'],
        data_aggiornamento=None, data_aggiornamento_confermata=False, output_dir=output,
        campo_iter_suolo='ITER_SUOLO', campo_iter_falda='ITER_FALDA', campo_tipo_soggetto='PUB_PRIV',
        tipo_soggetto_mapping=settings['legenda_pub_priv'], tipo_soggetto_mapping_confermato=True,
        nota_tipo_soggetto_mapping=settings['nota_legenda'], policy=PolicyConfig(**settings['policy']),
        template_defaults=settings['template_defaults'], template_defaults_notes=settings['template_defaults_notes'],
        record_overrides_csv=(root / settings['integrazioni_csv'] if settings.get('integrazioni_csv') else None),
        comuni=MunicipalityConfig(file=root / settings['comuni'], campo_codice='istat_comu', campo_nome='nome_comun',
            encoding='UTF-8', primary_for_multiple=settings['comune_principale_multicomune'],
            minimum_coverage_pct=settings.get('comuni_copertura_minima_pct', 100.0),
            dominant_primary_pct=settings.get('comune_principale_soglia_pct', 80.0)))


def motivo_mapping(r):
    if r['CONFLITTO_ITER']:
        return 'Codici discordanti tra Iter Suolo/Terra o Iter Acqua/Falda'
    if not r['ITER_ALMENO_UNO']:
        return 'Nessun codice ITER delle due matrici. Iter generico non sostituisce le matrici'
    if not r['ITER_ENTRAMBI']:
        return 'Codice ITER mancante per una matrice. Il vuoto non viene sostituito con 0'
    status = r['MAPPING_STATUS']
    reasons = {'PAIR_NOT_IN_REFERENCE': 'Coppia ITER assente da mase_pairs.csv',
        'ASSUMPTION_REQUIRES_VALIDATION': 'Caso 3: proposta subordinata a validazione',
        'UNRESOLVED_REQUIRES_CRITERIA_AND_INFORMATION': 'Caso 4: criteri/informazioni insufficienti o combinazione incoerente',
        'UNRESOLVED_REQUIRES_INFORMATION': 'Caso 5: informazioni insufficienti per scegliere SCP/SCC'}
    if r.get('MAPPING_REFERENCE_REQUIRES_REVIEW') and not r.get('MAPPING_REFERENCE_REVIEW_VALIDATED'):
        return 'Coppia con possibile errore nel riferimento: revisione necessaria'
    if r['MASE_MAPPING_READY']:
        return {1: 'Mapping univoco (caso 1)', 2: 'Mapping generico accettato (caso 2)',
            3: 'Proposta di mapping validata (caso 3)'}[r['MAPPING_CASE']]
    return reasons.get(status, 'Mapping bloccato dalla configurazione: ' + status)


def prepara_perimetri_kml(candidates):
    """Controlla e ripara le copie dei perimetri prima dell'assegnazione dei comuni."""
    groups = gpd.GeoDataFrame(candidates, geometry='geometry', crs=4326)
    # La chiave comprende il dataset anche nei SIN che riuniscono più KML.
    groups['_SRC_KEY'] = groups['CHIAVE_KML']
    groups, riparazioni_kml, _ = validate_and_prepare_geometries(groups, 'KML')
    usable = groups.geometry.notna()
    # Mantiene la stima del CRS sui candidati ITER usati per gli export.
    con_iter = groups.COLLEGATA_CON_ITER
    base_crs = usable & con_iter if con_iter.any() else usable
    crs = groups.loc[base_crs].estimate_utm_crs() if base_crs.any() else 'EPSG:32632'
    groups, riparazioni_metriche, _ = reproject_prepared_geometries(groups, crs, 'KML')
    traccia = defaultdict(list)
    for repairs in (riparazioni_kml, riparazioni_metriche):
        for repair in repairs.to_dict('records'):
            traccia[repair['SOURCE_KEY']].append({
                'Fase': repair['REPAIR_STAGE'], 'CRS': repair['REPAIR_CRS'],
                'Motivo': repair['VALIDITY_REASON'], 'Risultato make_valid': repair['MAKE_VALID_TYPE'],
            })
    groups['RIPARAZIONI_GEOMETRIA'] = [traccia[key] for key in groups['_SRC_KEY']]
    groups['GEOMETRY_ACCEPTED'] = groups.geometry.notna()
    groups['HAS_REPAIRED_FEATURES'] = groups.GEOMETRY_REPAIRED & groups.GEOMETRY_ACCEPTED
    groups['ERRORE_GEOMETRIA'] = groups['_ANALYSIS_ERROR']
    return groups


def analizza_sin(root, settings, specs, schema, reference, comuni, output):
    sin = specs[0]['sin']
    es, ks, source_notes = [], [], []
    for spec in specs:
        es.append(leggi_excel(root / spec['excel'], spec['dataset'], sin))
        ks.append(leggi_kml(root / spec['kml'], spec['dataset'], sin, spec['provenienza_kml']))
        if spec['provenienza_kml'] != 'NUOVO_ARCHIVIO':
            source_notes.append('Venezia: KML del nuovo archivio assente. Usato KML della pipeline precedente, non aggiornato al nuovo Excel')
    excel = pd.concat(es, ignore_index=True)
    kml = gpd.GeoDataFrame(pd.concat(ks, ignore_index=True), geometry='geometry', crs=4326)
    excel, kml = collega(excel, kml)
    cfg = crea_config(root, settings, sin, output, root / specs[0]['kml'])
    mapped = []
    mapping_by_source_row = {}
    for source_row, row in enumerate(excel.to_dict('records'), 1):
        m = map_mase_pair_to_mosaico(row['ITER_SUOLO'], row['ITER_FALDA'], reference, schema.code_lists,
            cfg.policy)
        # I conflitti degli alias e le matrici mancanti bloccano sempre l'assegnazione.
        if row['CONFLITTO_ITER'] or not row['ITER_ENTRAMBI']:
            m['MASE_MAPPING_READY'] = False
            if row['CONFLITTO_ITER']:
                m['MAPPING_STATUS'] = 'CONFLICTING_ITER_ALIASES'
        mapping_by_source_row[source_row] = m
        row.update(m)
        row['MOTIVO_MAPPING'] = motivo_mapping(row)
        mapped.append(row)
    excel = pd.DataFrame(mapped) if mapped else excel.assign(MASE_MAPPING_READY=False, MOTIVO_MAPPING='')
    defaults = read_sin_defaults(cfg.tabella_sin, sin)
    # L'indice fittizio _SRC_ROW qui identifica la riga Excel, mai una geometria SHP.
    excel['_SRC_ROW'] = range(1, len(excel) + 1)
    excel = excel.assign(
        ESPORTABILE=False, PRIMO_MOTIVO_ESCLUSIONE='', GEOMETRIA_PRONTA=False,
        CAMPI_OBBLIGATORI_MANCANTI='', ERRORI_TEMPLATE='', ESITO_COMUNE='',
    )
    by_id = {r['ID']: r for r in excel.to_dict('records') if r['COLLEGAMENTO_UNIVOCO']}
    candidates = []
    for row in kml.to_dict('records'):
        if not row['COLLEGAMENTO_UNIVOCO']:
            continue
        ex = by_id[row['ID']]
        candidates.append({**row, 'ID_AREA': row['ID'], 'KML_ID': row['ID'], 'NOME_AREA_KML': row['NOME_KML'] or ex['NOME_EXCEL'],
            'SHP_SOURCE_ROWS': [ex['_SRC_ROW']], 'ROW_SIDE': 'KML', 'MATCH_STATUS': 'UNIQUE',
            'INCOMPLETE_GROUP': False, 'KML_NAME_CONFLICT_WITHIN_ID': False,
            'NOME_USATO_DA': 'KML.nomeArea' if row['NOME_KML'] else 'Excel.Nome'})
    proc, rows = gpd.GeoDataFrame(columns=['geometry'], geometry='geometry', crs=4326), []
    output_crs = 'EPSG:32632'
    geometrie = {}
    esiti_comuni = []
    if candidates:
        controllate = prepara_perimetri_kml(candidates)
        geometrie = {r['ID_AREA']: r for r in controllate.drop(columns='geometry').to_dict('records')}
        controllate = comuni.assegna(controllate, cfg)
        esiti_comuni = controllate.drop(columns='geometry').to_dict('records')
        groups = controllate.loc[controllate.COLLEGATA_CON_ITER].copy()
    if candidates and not groups.empty:
        out_crs, label, _ = select_output_crs(groups.crs, None, schema.code_lists, cfg)
        proc, rows = build_mosaico_procedimento_table(
            groups, excel, defaults, reference, schema, cfg, out_crs, label,
            mapping_by_source_row=mapping_by_source_row,
        )
        output_crs = str(out_crs)
    lookup = {r['ID_AREA']: r for r in proc.to_dict('records')}
    if cfg.record_overrides_csv and cfg.comuni.primary_for_multiple == 'dominant_overlap':
        fields = ('MUNICIPALITY_STATUS', 'MUNICIPALITY_MAIN_CODE', 'MUNICIPALITY_SECONDARY_CODES',
                  'MUNICIPALITY_PRIMARY_REQUIRES_REVIEW', 'MUNICIPALITY_SECONDARIES_REQUIRE_REVIEW')
        for row in esiti_comuni:
            effective = lookup.get(row['ID_AREA'], row)
            row.update({field: effective[field] for field in fields})
    for i, r in excel.iterrows():
        p = lookup.get(r.ID)
        selected = bool(p and p['OUTPUT_SELECTED'])
        if not r.COLLEGATA:
            reason = r.ESITO_ID
        elif not r.COLLEGAMENTO_UNIVOCO:
            reason = 'ID_DUPLICATO_O_RELAZIONE_MULTIPLA'
        elif not r.ITER_ALMENO_UNO:
            reason = 'ITER_MATRICI_ASSENTI'
        elif not r.MASE_MAPPING_READY:
            reason = r.MOTIVO_MAPPING
        elif p and p['GEOMETRY_BLOCKING_REASONS'] == ['REPAIRED_GEOMETRY_REQUIRES_VALIDATION']:
            reason = 'GEOMETRIA_RIPARATA_DA_VALIDARE'
        elif p and not p['GEOMETRY_READY']:
            reason = 'GEOMETRIA_NON_VALIDA: ' + text(p.get('ERRORE_GEOMETRIA'))
        elif p and not p['REQUIRED_FIELDS_COMPLETE']:
            reason = 'CAMPI_OBBLIGATORI_MANCANTI: ' + '; '.join(p['MISSING_REQUIRED_FIELDS'])
        elif p and (p['TEMPLATE_VALIDATION_ERRORS'] or p['METADATA_BLOCKING_REASONS'] or p['PENDING_ASSUMPTIONS']):
            reason = 'CONTROLLI_TEMPLATE_O_METADATI: ' + '; '.join(map(text, p['TEMPLATE_VALIDATION_ERRORS'] + p['METADATA_BLOCKING_REASONS'] + p['PENDING_ASSUMPTIONS']))
        elif selected:
            reason = 'ESPORTATO_NEL_TEMPLATE'
        else:
            reason = 'ALTRO_BLOCCO: ' + text(p.get('READINESS_LEVEL') if p else 'NON_ELABORATO')
        excel.at[i, 'ESPORTABILE'] = selected
        excel.at[i, 'PRIMO_MOTIVO_ESCLUSIONE'] = reason
        excel.at[i, 'GEOMETRIA_PRONTA'] = bool(p and p['GEOMETRY_READY'])
        excel.at[i, 'CAMPI_OBBLIGATORI_MANCANTI'] = '; '.join(p['MISSING_REQUIRED_FIELDS']) if p else ''
        excel.at[i, 'ERRORI_TEMPLATE'] = '; '.join(p['TEMPLATE_VALIDATION_ERRORS']) if p else ''
        excel.at[i, 'ESITO_COMUNE'] = text(p.get('MUNICIPALITY_STATUS')) if p else ''
    for frame in (excel, kml):
        frame['GEOMETRIA_CONTROLLATA'] = frame.ID.isin(geometrie)
        for col, source in [('GEOMETRIA_VALIDA', 'GEOMETRY_ACCEPTED'),
                            ('GEOMETRIA_DA_RIPARARE', 'GEOMETRY_REPAIRED'),
                            ('GEOMETRIA_RIPARATA', 'HAS_REPAIRED_FEATURES')]:
            frame[col] = [geometrie.get(id_area, {}).get(source, False) for id_area in frame.ID]
    kml['ERRORE_GEOMETRIA'] = [geometrie.get(id_area, {}).get('ERRORE_GEOMETRIA', '') for id_area in kml.ID]
    kml['RIPARAZIONI_GEOMETRIA'] = [geometrie.get(id_area, {}).get('RIPARAZIONI_GEOMETRIA', []) for id_area in kml.ID]
    selected_ids = set(excel.loc[excel.ESPORTABILE.eq(True), 'ID'])
    mappable_ids = set(excel.loc[excel.COLLEGATA & excel.ITER_ALMENO_UNO & excel.MASE_MAPPING_READY, 'ID']) - {''}
    kml['MAPPABILE'] = kml.ID.isin(mappable_ids)
    kml['ESPORTABILE'] = kml.ID.isin(selected_ids)
    kml['PRIMO_MOTIVO_ESCLUSIONE'] = [
        ('ESPORTATO_NEL_TEMPLATE' if r['ID'] in selected_ids else
        (excel.loc[excel.ID.eq(r['ID']), 'PRIMO_MOTIVO_ESCLUSIONE'].iloc[0] if r['COLLEGAMENTO_UNIVOCO'] else r['ESITO_ID']))
        for r in kml.to_dict('records')]
    eligible = excel.COLLEGATA & excel.ITER_ALMENO_UNO
    da_riparare = int(kml.GEOMETRIA_DA_RIPARARE.sum())
    riparate = int(kml.GEOMETRIA_RIPARATA.sum())
    summary = {'SIN': sin, 'N_DATASET': len(specs), 'AREE_KML': len(kml), 'RIGHE_EXCEL': len(excel),
        'AREE_CON_RIGA_EXCEL': int(kml.COLLEGATA.sum()), 'AREE_SENZA_RIGA_EXCEL': int((~kml.COLLEGATA).sum()),
        'RIGHE_CON_AREA_KML': int(excel.COLLEGATA.sum()), 'RIGHE_SENZA_AREA_KML': int((~excel.COLLEGATA).sum()),
        'AREE_COLLEGATE_UNIVOCHE': int(kml.COLLEGAMENTO_UNIVOCO.sum()),
        'RIGHE_COLLEGATE_UNIVOCHE': int(excel.COLLEGAMENTO_UNIVOCO.sum()),
        'RIGHE_CON_ALMENO_UN_ITER': int(excel.ITER_ALMENO_UNO.sum()),
        'RIGHE_CON_ENTRAMBI_ITER': int(excel.ITER_ENTRAMBI.sum()),
        'RIGHE_CON_SOLO_ITER_GENERICO': int((excel.ITER_GENERICO_PRESENTE & ~excel.ITER_ALMENO_UNO).sum()),
        'AREE_COLLEGATE_CON_ITER': int(kml.COLLEGATA_CON_ITER.sum()),
        'AREE_COLLEGATE_CON_ITER_MAPPABILI': int(kml.MAPPABILE.sum()),
        'AREE_COLLEGATE_CON_ITER_NON_MAPPABILI': int((kml.COLLEGATA_CON_ITER & ~kml.MAPPABILE).sum()),
        'RIGHE_COLLEGATE_CON_ITER': int(eligible.sum()),
        'RIGHE_COLLEGATE_CON_ITER_MAPPABILI': int((eligible & excel.MASE_MAPPING_READY).sum()),
        'RIGHE_COLLEGATE_CON_ITER_NON_MAPPABILI': int((eligible & ~excel.MASE_MAPPING_READY).sum()),
        'RIGHE_COLLEGATE_UNIVOCHE_CON_ITER_MAPPABILI': int((eligible & excel.COLLEGAMENTO_UNIVOCO & excel.MASE_MAPPING_READY).sum()),
        'ESPORTABILI_MOSAICO': len(rows), 'GEOMETRIE_CONTROLLATE': len(geometrie),
        'GEOMETRIE_DA_RIPARARE': da_riparare, 'GEOMETRIE_RIPARATE': riparate,
        'GEOMETRIE_RIPARAZIONE_NON_RIUSCITA': da_riparare - riparate,
        'AREE_COMUNI_VALUTATI': sum(r['GEOMETRY_ACCEPTED'] for r in esiti_comuni),
        'AREE_COMUNE_PRINCIPALE_DA_RIVEDERE': sum(r['MUNICIPALITY_PRIMARY_REQUIRES_REVIEW'] for r in esiti_comuni),
        'AREE_COMUNI_SECONDARI_DA_RIVEDERE': sum(r['MUNICIPALITY_SECONDARIES_REQUIRE_REVIEW'] for r in esiti_comuni),
        'PROVENIENZA_KML': '; '.join(dict.fromkeys(s['provenienza_kml'] for s in specs)),
        'NOTE': ' | '.join(source_notes)}
    if summary['AREE_CON_RIGA_EXCEL'] + summary['AREE_SENZA_RIGA_EXCEL'] != len(kml):
        raise RuntimeError(f'{sin}: il totale degli abbinamenti KML non coincide')
    if summary['RIGHE_CON_AREA_KML'] + summary['RIGHE_SENZA_AREA_KML'] != len(excel):
        raise RuntimeError(f'{sin}: il totale degli abbinamenti Excel non coincide')
    if summary['GEOMETRIE_CONTROLLATE'] != summary['AREE_COLLEGATE_UNIVOCHE']:
        raise RuntimeError(f'{sin}: geometrie controllate e aree collegate univocamente non coincidono')
    if (summary['RIGHE_COLLEGATE_CON_ITER_MAPPABILI'] + summary['RIGHE_COLLEGATE_CON_ITER_NON_MAPPABILI']
            != summary['RIGHE_COLLEGATE_CON_ITER']):
        raise RuntimeError(f'{sin}: il conteggio degli esiti di mapping non coincide')
    if len(rows) != len(selected_ids):
        raise RuntimeError(f'{sin}: il numero di righe del template non coincide con gli ID selezionati')
    return {'sin': sin, 'specs': specs, 'excel': excel, 'kml': kml, 'procedimenti': proc,
        'esiti_comuni': esiti_comuni,
        'righe_template': rows, 'riepilogo': summary, 'config': cfg, 'schema': schema,
        'crs_output': output_crs, 'defaults': defaults}
