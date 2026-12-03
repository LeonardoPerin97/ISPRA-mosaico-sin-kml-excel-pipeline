"""Legge i record reali, senza fidarsi delle dimensioni dichiarate dagli Excel."""
from pathlib import Path
from collections import Counter
import pandas as pd
from mosaico_sin.utils import code, text
from mosaico_sin.xlsx_io import XlsxArchive
from mosaico_sin.vector_io import read_kml_preserving_extended_data


INTESTAZIONI = {nome.casefold(): nome for nome in (
    'id', 'Nome', 'Iter Suolo', 'Iter Terra', 'Iter Acqua', 'Iter Falda', 'Iter', 'Pub Priv',
)}
CAMPI_EXCEL = (
    'SIN', 'DATASET', 'FILE_EXCEL', 'FOGLIO', 'RIGA_EXCEL', 'CHIAVE_EXCEL', 'ID',
    'NOME_EXCEL', 'ITER_SUOLO', 'ITER_FALDA', 'VALORI_ALIAS_SUOLO', 'VALORI_ALIAS_FALDA',
    'CONFLITTO_ITER', 'ITER_ALMENO_UNO', 'ITER_ENTRAMBI', 'ITER_GENERICO_PRESENTE', 'PUB_PRIV',
)


def normalizza_id(value):
    # 123 (numero) e 123.0 diventano "123". "00123" resta "00123".
    return code(value)


def risolvi_alias(row, fields):
    """Due sinonimi concordanti sono un valore. Due codici diversi sono un conflitto."""
    values = list(dict.fromkeys(code(row.get(f)) for f in fields if text(row.get(f))))
    return (values[0] if len(values) == 1 else '', len(values) > 1, values)


def leggi_excel(path, dataset, sin):
    archive = XlsxArchive(path)
    candidates = []
    for name in archive.sheet_paths:
        rows = archive.rows(name)
        for n, row in rows.items():
            labels = {col: text(value) for col, value in row.items()}
            headers = {col: INTESTAZIONI.get(' '.join(label.split()).casefold(), label)
                       for col, label in labels.items()}
            if {'id', 'Nome'} <= set(headers.values()):
                candidates.append((name, n, headers, rows))
    if len(candidates) != 1:
        raise ValueError(f'{path}: intestazione id/Nome non univoca: {len(candidates)}')
    sheet, header, headers, rows = candidates[0]
    duplicates = sorted(name for name, count in Counter(headers.values()).items()
                        if count > 1 and name.casefold() in INTESTAZIONI)
    if duplicates:
        raise ValueError(f'{path}, foglio {sheet!r}, riga {header}: intestazioni duplicate {duplicates}')
    records = []
    for n, row in sorted(rows.items()):
        if n <= header or not any(text(v) for v in row.values()):
            continue
        source = {label: row.get(col) for col, label in headers.items()}
        soil, cs, vs = risolvi_alias(source, ['Iter Suolo', 'Iter Terra'])
        water, cw, vw = risolvi_alias(source, ['Iter Acqua', 'Iter Falda'])
        records.append({**source, 'SIN': sin, 'DATASET': dataset,
            'FILE_EXCEL': Path(path).name, 'FOGLIO': sheet, 'RIGA_EXCEL': n,
            'CHIAVE_EXCEL': f'{dataset}:{sheet}:{n}', 'ID': normalizza_id(source.get('id')),
            'NOME_EXCEL': text(source.get('Nome')), 'ITER_SUOLO': soil, 'ITER_FALDA': water,
            'VALORI_ALIAS_SUOLO': vs, 'VALORI_ALIAS_FALDA': vw,
            'CONFLITTO_ITER': cs or cw, 'ITER_ALMENO_UNO': bool(vs or vw),
            'ITER_ENTRAMBI': bool(soil and water and not (cs or cw)),
            'ITER_GENERICO_PRESENTE': bool(text(source.get('Iter'))),
            'PUB_PRIV': code(source.get('Pub Priv'))})
    columns = list(dict.fromkeys((*headers.values(), *CAMPI_EXCEL)))
    frame = pd.DataFrame.from_records(records, columns=columns)
    return frame.astype(dict.fromkeys(
        ('CONFLITTO_ITER', 'ITER_ALMENO_UNO', 'ITER_ENTRAMBI', 'ITER_GENERICO_PRESENTE'), bool
    ))


def leggi_kml(path, dataset, sin, provenance):
    frame = read_kml_preserving_extended_data(path, require_identity_fields=False, allow_empty=True)
    frame['ID'] = frame.get('id', pd.Series('', index=frame.index)).map(normalizza_id)
    frame['NOME_KML'] = frame.get('nomeArea', pd.Series('', index=frame.index)).map(text)
    frame['DATASET'], frame['SIN'] = dataset, sin
    frame['FILE_KML'] = Path(path).name
    frame['PLACEMARK'] = frame['_PLACEMARK']
    frame['CHIAVE_KML'] = [f'{dataset}:{n}' for n in frame.PLACEMARK]
    frame['PROVENIENZA_KML'] = provenance
    return frame


def collega(excel, kml):
    """Join per ID all'interno del SIN, senza moltiplicare le righe con un many-to-many."""
    excel, kml = excel.copy(), kml.copy()
    ec = Counter(x for x in excel.ID if x)
    kc = Counter(x for x in kml.ID if x)
    excel['N_AREE_KML'] = [kc[x] if x else 0 for x in excel.ID]
    excel['N_RIGHE_STESSO_ID'] = [ec[x] if x else 0 for x in excel.ID]
    kml['N_RIGHE_EXCEL'] = [ec[x] if x else 0 for x in kml.ID]
    kml['N_AREE_STESSO_ID'] = [kc[x] if x else 0 for x in kml.ID]
    excel['COLLEGATA'] = excel.N_AREE_KML.gt(0)
    excel['COLLEGAMENTO_UNIVOCO'] = excel.N_AREE_KML.eq(1) & excel.N_RIGHE_STESSO_ID.eq(1)
    kml['COLLEGATA'] = kml.N_RIGHE_EXCEL.gt(0)
    kml['COLLEGAMENTO_UNIVOCO'] = kml.N_RIGHE_EXCEL.eq(1) & kml.N_AREE_STESSO_ID.eq(1)
    iter_ids = set(excel.loc[excel.ITER_ALMENO_UNO, 'ID']) - {''}
    kml['COLLEGATA_CON_ITER'] = kml.ID.isin(iter_ids)
    excel['ESITO_ID'] = ['ID_ASSENTE' if not x else 'NESSUNA_AREA_KML' if not n else
        'COLLEGAMENTO_UNIVOCO' if u else 'ID_DUPLICATO_O_RELAZIONE_MULTIPLA'
        for x, n, u in zip(excel.ID, excel.N_AREE_KML, excel.COLLEGAMENTO_UNIVOCO)]
    kml['ESITO_ID'] = ['ID_ASSENTE' if not x else 'NESSUNA_RIGA_EXCEL' if not n else
        'COLLEGAMENTO_UNIVOCO' if u else 'ID_DUPLICATO_O_RELAZIONE_MULTIPLA'
        for x, n, u in zip(kml.ID, kml.N_RIGHE_EXCEL, kml.COLLEGAMENTO_UNIVOCO)]
    return excel, kml
