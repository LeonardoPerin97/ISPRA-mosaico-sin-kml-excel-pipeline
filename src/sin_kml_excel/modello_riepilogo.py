"""Compila il modello del riepilogo sintetico mantenendo le tabelle Excel."""
from copy import deepcopy
from math import ceil
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree as E

from mosaico_sin.xlsx_io import M, NS, XlsxArchive, _set_cell_value, col_label


MODELLO_SINTETICO = Path('reference_inputs/Modello_riepilogo_generale_sintetico.xlsx')
RIGA_INTESTAZIONI = 4
PRIMA_RIGA = RIGA_INTESTAZIONI + 1
ALTRI_CASI = 'MAPPING_RIUSCITO_ALTRI_CASI_VALIDATI'


def scrivi_riepilogo_sintetico(modello, output, schede):
    archive = XlsxArchive(modello)
    for i, (nome, record) in enumerate(schede.items(), 1):
        sheet = archive.sheet(nome)
        table_path = f'xl/tables/table{i}.xml'
        table = E.fromstring(archive.parts[table_path])
        colonne_tabella = table.find('m:tableColumns', NS)
        colonne = [c.get('name') for c in colonne_tabella]
        dati = sheet.find('m:sheetData', NS)
        gruppo, header, dispari, pari, totale = list(dati)[2:]

        if any(ALTRI_CASI in row for row in record):
            j = len(colonne) + 1
            col = col_label(j)
            colonne.append(ALTRI_CASI)
            E.SubElement(colonne_tabella, M + 'tableColumn', id=str(j), name=ALTRI_CASI)
            colonne_tabella.set('count', str(j))
            E.SubElement(sheet.find('m:cols', NS), M + 'col', min=str(j), max=str(j),
                         width='24', customWidth='1')
            for row in (gruppo, header, pari, dispari, totale):
                cell = deepcopy(row[14])  # Stesso stile di MAPPING_RIUSCITO_CASI_1_2.
                cell.set('r', col + row.get('r'))
                _set_cell_value(cell, ALTRI_CASI if row is header else None)
                row.append(cell)
                row.set('spans', f'1:{j}')

        ultimo = col_label(len(colonne))
        ultima_riga = RIGA_INTESTAZIONI + len(record)
        riga_totale = ultima_riga + 1
        if i == 1:
            _set_cell_value(dati[1][0], f'{len(record)} SIN')
        for row in (pari, dispari, totale):
            dati.remove(row)

        larghezze = {j: float(c.get('width')) for c in sheet.findall('m:cols/m:col', NS)
                     for j in range(int(c.get('min')), int(c.get('max')) + 1)}
        for indice, valori in enumerate(record, PRIMA_RIGA):
            row = deepcopy(dispari if indice % 2 else pari)
            riga_modello = row.get('r')
            row.set('r', str(indice))
            row.set('spans', f'1:{len(colonne)}')
            righe_testo = 1
            for j, (cell, colonna) in enumerate(zip(row, colonne), 1):
                cell.set('r', f'{col_label(j)}{indice}')
                valore = valori.get(colonna, 0) if colonna == ALTRI_CASI else valori[colonna]
                formula = cell.find('m:f', NS)
                if formula is not None:
                    formula.text = re.sub(rf'(?<=[A-Z]){riga_modello}(?!\d)', str(indice), formula.text)
                _set_cell_value(cell, None if valore == '' else valore)
                if isinstance(valore, str):
                    righe_testo = max(righe_testo, ceil(len(valore) / (larghezze[j] * 0.88)))
            row.set('ht', str(min(409, max(31.5, 12 * righe_testo + 7.5))))
            dati.append(row)

        totale.set('r', str(riga_totale))
        totale.set('spans', f'1:{len(colonne)}')
        for j, (cell, colonna) in enumerate(zip(totale, colonne), 1):
            col = col_label(j)
            cell.set('r', f'{col}{riga_totale}')
            formula = cell.find('m:f', NS)
            if formula is not None:
                formula.text = f'SUM({col}{PRIMA_RIGA}:{col}{ultima_riga})' if record else '0'
                _set_cell_value(cell, sum(row.get(colonna, 0) for row in record))
        dati.append(totale)
        sheet.find('m:dimension', NS).set('ref', f'A1:{ultimo}{riga_totale}')
        ref = f'A{RIGA_INTESTAZIONI}:{ultimo}{ultima_riga}'
        table.set('ref', ref)
        table.find('m:autoFilter', NS).set('ref', ref)
        archive.parts[table_path] = E.tostring(table)
        archive.parts[archive.sheet_paths[nome]] = E.tostring(sheet)

    with ZipFile(output, 'w', ZIP_DEFLATED) as z:
        for name, content in archive.parts.items():
            z.writestr(name, content)
