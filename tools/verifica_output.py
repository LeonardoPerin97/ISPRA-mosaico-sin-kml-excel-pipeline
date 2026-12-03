"""Controlli sui risultati già scritti: non riesegue il mapping né modifica file."""
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import geopandas as gpd
import pandas as pd
import fiona
from lxml import etree
from mosaico_sin.xlsx_io import XlsxArchive, TemplateSchema, NS
from mosaico_sin.utils import sha256, text
from sin_kml_excel.esportazione import slug


def verifica(root, output):
    settings = json.loads((root / 'configs/impostazioni.json').read_text(encoding='utf-8'))
    original = XlsxArchive(root / settings['template'])
    schema = TemplateSchema(original)
    summary = pd.read_csv(output / 'Riepilogo_generale.csv', sep=';')
    all_ids = []
    for row in summary.to_dict('records'):
        folder = output / slug(row['SIN'])
        excel = XlsxArchive(folder / 'MOSAICO_compilato.xlsx')
        rows = excel.rows('PROCEDIMENTO')
        id_col = schema.col('Codice del procedimento')
        ids = [text(r[id_col]) for n, r in sorted(rows.items()) if n >= schema.start_row and text(r.get(id_col))]
        shape = gpd.read_file(folder / 'shapefile_mosaico/perimetrazione.shp')
        gpkg = gpd.read_file(folder / 'perimetrazioni_mosaico.gpkg')
        if ids != shape.COD_REG.map(text).tolist() or ids != gpkg.COD_REG.map(text).tolist():
            raise ValueError(f'{folder}: ID diversi tra Excel, shapefile e GeoPackage')
        if len(ids) != row['ESPORTABILI_MOSAICO']:
            raise ValueError(f'{folder}: numero di ID diverso dal riepilogo')
        if shape.crs != gpkg.crs or not shape.geometry.is_valid.all():
            raise ValueError(f'{folder}: CRS diversi o geometrie dello shapefile non valide')
        if len(shape) and not shape.geometry.geom_equals(gpkg.geometry).all():
            raise ValueError(f'{folder}: geometrie diverse tra shapefile e GeoPackage')
        with fiona.open(folder / 'shapefile_mosaico/perimetrazione.shp') as source:
            if source.schema['properties'] != {'COD_REG': 'str:50', 'TIPO_PERIM': 'str:3', 'DATA_AGG': 'date'}:
                raise ValueError(f'{folder}: schema degli attributi shapefile diverso da quello previsto')
        if set(excel.parts) != set(original.parts):
            raise ValueError(f'{folder}: struttura del template Excel modificata')
        for part, content in original.parts.items():
            if part != original.sheet_paths['PROCEDIMENTO'] and excel.parts[part] != content:
                raise ValueError(f'{folder}: parte del template modificata fuori da PROCEDIMENTO: {part}')
        for tag in ['dataValidations', 'conditionalFormatting', 'extLst', 'mergeCells', 'sheetProtection']:
            actual_rules = [etree.tostring(x) for x in excel.sheet('PROCEDIMENTO').findall(f'm:{tag}', NS)]
            expected_rules = [etree.tostring(x) for x in original.sheet('PROCEDIMENTO').findall(f'm:{tag}', NS)]
            if actual_rules != expected_rules:
                raise ValueError(f'{folder}: regole Excel modificate per {tag}')
        actual_cells = excel.cells('PROCEDIMENTO')
        for ref, cell in original.cells('PROCEDIMENTO').items():
            f = cell.find('m:f', NS)
            if f is not None:
                actual_cell = actual_cells.get(ref)
                other = actual_cell.find('m:f', NS) if actual_cell is not None else None
                if other is None or f.text != other.text:
                    raise ValueError(f'{folder}: formula Excel modificata o mancante nella cella {ref}')
        if row['AREE_CON_RIGA_EXCEL'] + row['AREE_SENZA_RIGA_EXCEL'] != row['AREE_KML']:
            raise ValueError(f'{folder}: i conteggi degli abbinamenti KML non coincidono')
        if row['RIGHE_CON_AREA_KML'] + row['RIGHE_SENZA_AREA_KML'] != row['RIGHE_EXCEL']:
            raise ValueError(f'{folder}: i conteggi degli abbinamenti Excel non coincidono')
        if (row['RIGHE_COLLEGATE_CON_ITER_MAPPABILI'] + row['RIGHE_COLLEGATE_CON_ITER_NON_MAPPABILI']
                != row['RIGHE_COLLEGATE_CON_ITER']):
            raise ValueError(f'{folder}: i conteggi degli esiti di mapping non coincidono')
        all_ids.extend(ids)
    if len(all_ids) != len(set(all_ids)):
        raise ValueError(f'{output}: ID esportati ripetuti tra SIN')
    manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    for source in manifest['FONTI'] + manifest.get('RIFERIMENTI', []):
        path = root / source['Percorso']
        if sha256(path) != source['SHA256']:
            raise ValueError(f'Input modificato: {path}')
    for name, digest in manifest['FILE_OUTPUT'].items():
        if sha256(output / name) != digest:
            raise ValueError(f'Output modificato: {output / name}')
    print(f"Verifica superata: {len(summary)} SIN; {len(all_ids)} ID esportati; template, geometrie, schemi e impronte coerenti.")


if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser()
    parser.add_argument('--cartella', default='outputs/risultati_comuni')
    args = parser.parse_args()
    p = Path(args.cartella)
    verifica(root, p if p.is_absolute() else root / p)
