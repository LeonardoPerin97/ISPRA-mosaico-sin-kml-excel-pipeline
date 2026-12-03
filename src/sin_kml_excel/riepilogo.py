"""Conteggi per riga Excel, dalla verifica del collegamento fino al template."""
from collections import Counter


SCHEDA_ESITI = 'Esiti ITER e caricamento'
SCHEDA_DETTAGLIO = 'Dettaglio esiti'
SCHEDA_COMUNI = 'Comuni per area'
COLONNE_DETTAGLIO = ['SIN', 'Fase', 'Caso', 'Motivo', 'ITER suolo', 'ITER falda', 'Dettaglio', 'N righe']
FILE_SINTETICO = 'Riepilogo_generale_sintetico.xlsx'
SCHEDE_SINTETICHE = ('Riepilogo SIN', 'Iter e caricamento')
ESITO_REVISIONE_COMUNI = 'Esito revisione comuni'
ESITI_REVISIONE_COMUNI = {
    (False, False): 'Assegnazione comunale definita',
    (True, False): 'Solo principale da verificare',
    (False, True): 'Solo secondari da confermare',
    (True, True): 'Principale e secondari da verificare',
}
COLONNE_REVISIONE_COMUNI = {
    'AREE_SOLO_COMUNE_PRINCIPALE_DA_RIVEDERE': ESITI_REVISIONE_COMUNI[True, False],
    'AREE_SOLO_COMUNI_SECONDARI_DA_RIVEDERE': ESITI_REVISIONE_COMUNI[False, True],
    'AREE_COMUNI_PRINCIPALE_E_SECONDARI_DA_RIVEDERE': ESITI_REVISIONE_COMUNI[True, True],
}
COLONNE_SINTESI = (
    'SIN', 'N_DATASET', 'AREE_KML', 'RIGHE_EXCEL', 'AREE_CON_RIGA_EXCEL',
    'AREE_SENZA_RIGA_EXCEL', 'RIGHE_CON_AREA_KML', 'RIGHE_SENZA_AREA_KML',
    'AREE_COLLEGATE_UNIVOCHE', 'RIGHE_COLLEGATE_UNIVOCHE', 'GEOMETRIE_CONTROLLATE',
    'GEOMETRIE_DA_RIPARARE', 'GEOMETRIE_RIPARATE', 'GEOMETRIE_RIPARAZIONE_NON_RIUSCITA',
    'AREE_COMUNI_VALUTATI', *COLONNE_REVISIONE_COMUNI,
    'RIGHE_CON_ALMENO_UN_ITER',
    'RIGHE_CON_ENTRAMBI_ITER', 'RIGHE_CON_SOLO_ITER_GENERICO', 'AREE_COLLEGATE_CON_ITER',
    'AREE_COLLEGATE_CON_ITER_MAPPABILI', 'AREE_COLLEGATE_CON_ITER_NON_MAPPABILI',
    'ESPORTABILI_MOSAICO',
)

MOTIVI_INIZIALI = {
    'ID_ASSENTE': 'ID Excel assente',
    'NESSUNA_AREA_KML': 'Nessuna area KML corrispondente',
    'ID_DUPLICATO_O_RELAZIONE_MULTIPLA': 'ID duplicato o relazione multipla',
    'CONFLITTO_ITER': 'Codici ITER discordanti tra alias',
    'ITER_ASSENTI': 'Entrambi i codici ITER di matrice assenti',
    'ITER_PARZIALI': 'Codice ITER assente per una matrice',
    'COPPIA_ASSENTE': 'Coppia ITER assente da mase_pairs.csv',
}


def esclusione_iniziale(row):
    if not row['COLLEGAMENTO_UNIVOCO']:
        return row['ESITO_ID']
    if row['CONFLITTO_ITER']:
        return 'CONFLITTO_ITER'
    if not row['ITER_ALMENO_UNO']:
        return 'ITER_ASSENTI'
    if not row['ITER_ENTRAMBI']:
        return 'ITER_PARZIALI'
    if row['MAPPING_STATUS'] == 'PAIR_NOT_IN_REFERENCE':
        return 'COPPIA_ASSENTE'
    return None


def tabelle_esiti(sin, excel):
    esclusi, casi, caricabili, non_caricabili, dettaglio = (Counter() for _ in range(5))
    for row in excel.to_dict('records'):
        motivo = esclusione_iniziale(row)
        if motivo:
            esclusi[motivo] += 1
            suolo, falda = (row['ITER_SUOLO'], row['ITER_FALDA']) if motivo == 'COPPIA_ASSENTE' else ('', '')
            dettaglio[('Prima dei casi', None, MOTIVI_INIZIALI[motivo], suolo, falda, '')] += 1
            continue

        caso = int(row['MAPPING_CASE'])
        casi[caso] += 1
        if not row['MASE_MAPPING_READY']:
            suolo, falda, nota = '', '', ''
            if caso in (1, 2):
                suolo, falda = row['ITER_SUOLO'], row['ITER_FALDA']
                nota = row.get('MAPPING_NOTE', '')
                if (row.get('MAPPING_REFERENCE_REQUIRES_REVIEW')
                        and not row.get('MAPPING_REFERENCE_REVIEW_VALIDATED')
                        and {suolo, falda} == {'1000', '73'}):
                    nota = ('Il codice 1000 indica la bonifica certificata della matrice in cui è inserito. '
                            'Il codice 73 indica un progetto di bonifica approvato per entrambe le matrici, '
                            'includendo quindi quella già indicata come conclusa con 1000. '
                            'Verificare se 73 è corretto o se si intendeva un codice riferito alla sola altra matrice.')
            dettaglio[('Mapping non riuscito', caso, row['MOTIVO_MAPPING'], suolo, falda, nota)] += 1
        elif row['ESPORTABILE']:
            caricabili[caso] += 1
        else:
            non_caricabili[caso] += 1
            motivo, _, info = row['PRIMO_MOTIVO_ESCLUSIONE'].partition(': ')
            dettaglio[('Mapping riuscito, caricamento bloccato', caso, motivo, '', '', info)] += 1

    n_casi = casi.total()
    n_mappabili = caricabili.total() + non_caricabili.total()
    riepilogo = {
        'SIN': sin, 'Righe Excel': len(excel), 'Escluse prima dei casi': esclusi.total(),
        **{label: esclusi[key] for key, label in MOTIVI_INIZIALI.items()},
        'Coppie assenti (suolo / falda)': '; '.join(
            f'{suolo} / {falda} ({n})'
            for (_, _, motivo, suolo, falda, _), n in sorted(dettaglio.items())
            if motivo == MOTIVI_INIZIALI['COPPIA_ASSENTE']),
        'Righe con caso assegnato': n_casi, **{f'Caso {i}': casi[i] for i in range(1, 6)},
        'Mapping riuscito': n_mappabili, 'Mapping non riuscito tra i casi': n_casi - n_mappabili,
        'Righe non mappabili (totale)': len(excel) - n_mappabili,
        **{label: n for i in (1, 2) for label, n in (
            (f'Caso {i} mappato e caricabile', caricabili[i]),
            (f'Caso {i} mappato ma non caricabile', non_caricabili[i]))},
        'Caricabili (tutti i casi)': caricabili.total(),
        'Mappate ma non caricabili (tutti i casi)': non_caricabili.total(),
    }
    righe_dettaglio = [dict(zip(COLONNE_DETTAGLIO, (sin, *key, n))) for key, n in sorted(dettaglio.items())]
    return {SCHEDA_ESITI: [riepilogo], SCHEDA_DETTAGLIO: righe_dettaglio}


def tabelle_sintetiche(riepilogo, tabelle):
    """Due tabelle generali. Le esclusioni sono conteggiate al primo blocco."""
    sin = riepilogo['SIN']
    esiti = tabelle[SCHEDA_ESITI][0]
    dettagli = tabelle[SCHEDA_DETTAGLIO]
    revisioni = Counter(row[ESITO_REVISIONE_COMUNI] for row in tabelle[SCHEDA_COMUNI])
    if sum(revisioni[esito] for esito in ESITI_REVISIONE_COMUNI.values()) != riepilogo['AREE_COMUNI_VALUTATI']:
        raise RuntimeError(f'{sin}: le categorie di revisione comunale non coprono tutte le aree valutate')
    sintesi = {**riepilogo, **{col: revisioni[esito] for col, esito in COLONNE_REVISIONE_COMUNI.items()}}
    blocchi_mapping, blocchi_caricamento = Counter(), Counter()
    mapping_non_riuscito = Counter()
    for row in dettagli:
        n = row['N righe']
        if row['Fase'] == 'Mapping non riuscito':
            mapping_non_riuscito[row['Caso']] += n
            if row['Caso'] in (1, 2):
                blocchi_mapping[row['ITER suolo'], row['ITER falda'], row['Motivo'], row['Dettaglio']] += n
        elif row['Fase'] == 'Mapping riuscito, caricamento bloccato':
            blocchi_caricamento[row['Motivo'], row['Dettaglio']] += n

    campi_mancanti = sum(n for (motivo, _), n in blocchi_caricamento.items()
                        if motivo == 'CAMPI_OBBLIGATORI_MANCANTI')
    geometrie_non_valide = sum(n for (motivo, _), n in blocchi_caricamento.items()
                              if motivo == 'GEOMETRIA_NON_VALIDA')
    mapping_riuscito_1_2 = sum(esiti[f'Caso {caso} mappato e caricabile']
                             + esiti[f'Caso {caso} mappato ma non caricabile'] for caso in (1, 2))
    campi = sorted({campo for (motivo, info) in blocchi_caricamento
                    if motivo == 'CAMPI_OBBLIGATORI_MANCANTI' for campo in info.split('; ') if campo})
    motivi_caricamento = Counter()
    for (motivo, _), n in blocchi_caricamento.items():
        motivi_caricamento[motivo] += n
    descrizioni = []
    for motivo, n in sorted(motivi_caricamento.items()):
        label = motivo.replace('_', ' ').capitalize()
        dettaglio = ' - ' + ', '.join(campi) if motivo == 'CAMPI_OBBLIGATORI_MANCANTI' and campi else ''
        descrizioni.append(f'{label} ({n}){dettaglio}')
    univoche = riepilogo['RIGHE_COLLEGATE_UNIVOCHE']
    if univoche != riepilogo['AREE_COLLEGATE_UNIVOCHE']:
        raise RuntimeError(f'{sin}: conteggi dei collegamenti univoci diversi tra Excel e KML')
    base_mapping = esiti['Righe con caso assegnato']
    coppie_assenti = esiti[MOTIVI_INIZIALI['COPPIA_ASSENTE']]
    riga = {
        'SIN': riepilogo['SIN'], 'AREE_KML': riepilogo['AREE_KML'],
        'RIGHE_EXCEL': riepilogo['RIGHE_EXCEL'],
        'AREE_KML_E_RIGHE_EXCEL_COLLEGATE_UNIVOCHE': univoche,
        'ITER_ASSENTI_ENTRAMBE_LE_MATRICI': esiti[MOTIVI_INIZIALI['ITER_ASSENTI']],
        'ITER_ASSENTE_UNA_MATRICE': esiti[MOTIVI_INIZIALI['ITER_PARZIALI']],
        'ITER_DISCORDANTI': esiti[MOTIVI_INIZIALI['CONFLITTO_ITER']],
        'COPPIA_ITER_ASSENTE_DAL_CSV': coppie_assenti,
        'COPPIE_ASSENTI_SUOLO_FALDA': esiti['Coppie assenti (suolo / falda)'],
        'AREE_KML_E_RIGHE_EXCEL_COLLEGATE_UNIVOCHE_CON_ITER_ENTRAMBE_MATRICI': base_mapping + coppie_assenti,
        'AREE_KML_E_RIGHE_EXCEL_COLLEGATE_UNIVOCHE_CON_ITER_ENTRAMBE_MATRICI_MAPPABILI': base_mapping,
        'MAPPING_NON_RIUSCITO_CASI_3_4_5': sum(mapping_non_riuscito[c] for c in (3, 4, 5)),
        'MAPPING_BLOCCATO_CASI_1_2': blocchi_mapping.total(),
        'MOTIVI_MAPPING_BLOCCATO_CASI_1_2': '; '.join(
            f'Suolo {suolo} / falda {falda} ({n} righe) - {motivo}. {nota}'
            for (suolo, falda, motivo, nota), n in sorted(blocchi_mapping.items())),
        'MAPPING_RIUSCITO_CASI_1_2': mapping_riuscito_1_2,
        'MAPPATO_MA_NON_CARICABILE': esiti['Mappate ma non caricabili (tutti i casi)'],
        'NON_CARICABILE_CAMPI_OBBLIGATORI_MANCANTI': campi_mancanti,
        'NON_CARICABILE_GEOMETRIA_NON_VALIDA': geometrie_non_valide,
        'NON_CARICABILE_ALTRI_CONTROLLI': blocchi_caricamento.total() - campi_mancanti - geometrie_non_valide,
        'MOTIVI_NON_CARICABILE': '; '.join(descrizioni),
        'MAPPATO_E_CARICABILE': esiti['Caricabili (tutti i casi)'],
    }
    altri_mapping_riusciti = esiti['Mapping riuscito'] - mapping_riuscito_1_2
    if altri_mapping_riusciti:
        riga['MAPPING_RIUSCITO_ALTRI_CASI_VALIDATI'] = altri_mapping_riusciti
    esclusi_prima_mapping = sum(riga[k] for k in ('ITER_ASSENTI_ENTRAMBE_LE_MATRICI',
        'ITER_ASSENTE_UNA_MATRICE', 'ITER_DISCORDANTI', 'COPPIA_ITER_ASSENTE_DAL_CSV'))
    if esclusi_prima_mapping + base_mapping != univoche:
        raise RuntimeError(f'{sin}: il totale delle righe valutate e delle esclusioni prima del mapping non coincide')
    esiti_mapping = sum(riga[k] for k in ('MAPPING_NON_RIUSCITO_CASI_3_4_5',
        'MAPPING_BLOCCATO_CASI_1_2', 'MAPPING_RIUSCITO_CASI_1_2')) + altri_mapping_riusciti
    if esiti_mapping != base_mapping:
        raise RuntimeError(f'{sin}: il totale degli esiti di mapping non coincide con i casi assegnati')
    if blocchi_caricamento.total() != riga['MAPPATO_MA_NON_CARICABILE']:
        raise RuntimeError(f'{sin}: i motivi di blocco non coprono tutte le righe mappate non caricabili')
    if riga['MAPPATO_MA_NON_CARICABILE'] + riga['MAPPATO_E_CARICABILE'] != esiti['Mapping riuscito']:
        raise RuntimeError(f'{sin}: gli esiti di caricabilità non coprono tutte le righe mappate')
    return {
        SCHEDE_SINTETICHE[0]: [{col: sintesi[col] for col in COLONNE_SINTESI}],
        SCHEDE_SINTETICHE[1]: [riga],
    }
