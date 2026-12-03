"""Lettura OOXML e modifica chirurgica: nessun round-trip tramite librerie che perdono estensioni Excel."""
from __future__ import annotations

import copy
import math
import posixpath
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree as E

from .utils import code, dumps, normalize_name, text

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
      'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
M = '{' + NS['m'] + '}'


def col_number(label: str) -> int:
    n = 0
    for c in label.upper():
        n = n * 26 + ord(c) - 64
    return n


def col_label(number: int) -> str:
    s = ''
    while number:
        number, r = divmod(number - 1, 26)
        s = chr(65 + r) + s
    return s


def split_cell(ref: str) -> tuple[str, int]:
    match = re.fullmatch(r'\$?([A-Z]+)\$?(\d+)', ref)
    if not match:
        raise ValueError(f'Riferimento Excel non supportato: {ref}')
    return match[1], int(match[2])


def range_bounds(ref: str) -> tuple[int, int, int, int]:
    parts = ref.split(':')
    a, r1 = split_cell(parts[0])
    b, r2 = split_cell(parts[-1])
    return col_number(a), r1, col_number(b), r2


def excel_date(serial: float, date1904: bool = False) -> datetime:
    return datetime(1904, 1, 1) + timedelta(days=serial) if date1904 else datetime(1899, 12, 30) + timedelta(days=serial)


def date_serial(value: date | datetime, date1904: bool = False) -> float:
    dt = value if isinstance(value, datetime) else datetime.combine(value, datetime.min.time())
    epoch = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 30)
    return (dt - epoch).total_seconds() / 86400


class XlsxArchive:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        with ZipFile(path) as z:
            self.parts = {name: z.read(name) for name in z.namelist()}
        self.workbook = E.fromstring(self.parts['xl/workbook.xml'])
        rels = E.fromstring(self.parts['xl/_rels/workbook.xml.rels'])
        targets = {n.get('Id'): posixpath.normpath(posixpath.join('xl', n.get('Target').lstrip('/')))
                   if not n.get('Target').startswith('/') else n.get('Target').lstrip('/') for n in rels}
        self.sheet_paths = {s.get('name'): targets[s.get('{' + NS['r'] + '}id')]
                            for s in self.workbook.findall('m:sheets/m:sheet', NS)}
        self.strings = []
        if 'xl/sharedStrings.xml' in self.parts:
            self.strings = [''.join(t.text or '' for t in n.findall('.//m:t', NS))
                            for n in E.fromstring(self.parts['xl/sharedStrings.xml']).findall('m:si', NS)]
        pr = self.workbook.find('m:workbookPr', NS)
        self.date1904 = pr is not None and pr.get('date1904') in {'1', 'true'}
        self.styles = E.fromstring(self.parts['xl/styles.xml']) if 'xl/styles.xml' in self.parts else None
        self._sheets: dict[str, Any] = {}

    def sheet(self, name: str) -> Any:
        if name not in self.sheet_paths:
            raise ValueError(f'Foglio {name!r} assente; presenti: {list(self.sheet_paths)}')
        if name not in self._sheets:
            self._sheets[name] = E.fromstring(self.parts[self.sheet_paths[name]])
        return self._sheets[name]

    def cell_value(self, cell: Any) -> Any:
        if cell is None:
            return None
        v = cell.find('m:v', NS)
        if cell.get('t') == 'inlineStr':
            return ''.join(t.text or '' for t in cell.findall('m:is//m:t', NS))
        if v is None or v.text is None:
            return None
        if cell.get('t') == 's':
            return self.strings[int(v.text)]
        if cell.get('t') in {'str', 'e'}:
            return v.text
        if cell.get('t') == 'b':
            return v.text == '1'
        try:
            n = float(v.text)
            return int(n) if n.is_integer() else n
        except ValueError:
            return v.text

    def cells(self, name: str) -> dict[str, Any]:
        return {c.get('r'): c for c in self.sheet(name).findall('m:sheetData/m:row/m:c', NS)}

    def values(self, name: str) -> dict[str, Any]:
        return {
            ref: self.cell_value(cell)
            for ref, cell in self.cells(name).items()
            if len(cell) and (cell.find(M + 'v') is not None or cell.find(M + 'is') is not None)
        }

    def rows(self, name: str) -> dict[int, dict[str, Any]]:
        rows: dict[int, dict[str, Any]] = {}
        for ref, value in self.values(name).items():
            col, row = split_cell(ref)
            rows.setdefault(row, {})[col] = value
        return rows

    def is_date_cell(self, cell: Any) -> bool:
        if self.styles is None:
            return False
        xf = self.styles.find('m:cellXfs', NS)[int(cell.get('s', '0'))]
        fmt = int(xf.get('numFmtId', '0'))
        if 14 <= fmt <= 22 or 45 <= fmt <= 47:
            return True
        formats = {int(x.get('numFmtId')): x.get('formatCode') for x in self.styles.findall('m:numFmts/m:numFmt', NS)}
        pattern = re.sub(r'"[^"]*"|\[[^\]]*\]', '', formats.get(fmt, '')).lower()
        return bool(re.search(r'[dy]', pattern))

    def font_is_red(self, cell: Any) -> bool:
        if self.styles is None:
            return False
        xf = self.styles.find('m:cellXfs', NS)[int(cell.get('s', '0'))]
        font = self.styles.find('m:fonts', NS)[int(xf.get('fontId', '0'))]
        color = font.find('m:color', NS)
        return color is not None and color.get('rgb', '').upper().endswith('FF0000')


@dataclass
class CodeLists:
    lists: dict[str, dict[str, str]]
    groups: dict[tuple[str, str], str]

    @classmethod
    def read(cls, archive: XlsxArchive) -> CodeLists:
        lists: dict[str, dict[str, str]] = {}
        groups = {}
        for row in archive.rows('CODE_LIST').values():
            domain, c, label = text(row.get('A')), code(row.get('B')), text(row.get('C'))
            if domain and c and label:
                # I menu GRP_* scelgono la descrizione in colonna B, mentre C è
                # un nome definito per il menu dipendente (non il valore da scrivere).
                if domain.startswith('GRP_'):
                    label = c
                if c in lists.setdefault(domain, {}) and lists[domain][c] != label:
                    raise ValueError(f'CODE_LIST duplicata e discordante: {domain}/{c}')
                lists[domain][c] = label
                if row.get('D'):
                    groups[(domain, c)] = text(row['D'])
        return cls(lists, groups)

    def resolve(self, domain: str, value: Any) -> str | None:
        if not text(value):
            return None
        options = self.lists.get(domain)
        if options is None:
            raise ValueError(f'Code list assente: {domain}')
        if code(value) in options:
            return options[code(value)]
        if text(value) in options.values():
            return text(value)
        matches = [v for v in options.values() if normalize_name(v) == normalize_name(value)]
        if len(matches) == 1:
            return matches[0]
        raise ValueError(f'Valore non ammesso o ambiguo in {domain}: {value!r}')

    def inverse(self, domain: str, value: Any) -> str | None:
        if not text(value):
            return None
        label = self.resolve(domain, value)
        matches = [c for c, v in self.lists[domain].items() if v == label]
        if len(matches) != 1:
            raise ValueError(f'Descrizione non univoca in {domain}: {label}')
        return matches[0]


class TemplateSchema:
    def __init__(self, archive: XlsxArchive):
        self.archive = archive
        self.root = archive.sheet('PROCEDIMENTO')
        self.rows = archive.rows('PROCEDIMENTO')
        headers = [r for r, row in self.rows.items() if any(normalize_name(v) == 'codice del procedimento' for v in row.values())
                   and any(normalize_name(v) == 'arpa appa competente' for v in row.values())]
        if len(headers) != 1:
            raise ValueError(f'Riga intestazioni PROCEDIMENTO non univoca: {headers}')
        self.header_row = headers[0]
        starts = [r for r, row in self.rows.items() if r > self.header_row and any(text(v).upper() == 'DATI' for v in row.values())]
        if len(starts) != 1:
            raise ValueError(f'Inizio DATI non univoco: {starts}')
        self.start_row = starts[0]
        self.headers = {c: text(v) for c, v in self.rows[self.header_row].items()
                        if normalize_name(v) != 'nome campo rosso obbligatorio'}
        self._columns_by_name: dict[str, list[str]] = {}
        for column, label in self.headers.items():
            self._columns_by_name.setdefault(normalize_name(label), []).append(column)
        self.end_row = min((range_bounds(x.get('sqref'))[3] for x in self.root.findall('m:dataValidations/m:dataValidation', NS)
                            if x.get('type') == 'textLength' and range_bounds(x.get('sqref'))[0] == col_number(self.col('Codice del procedimento'))), default=0)
        if self.end_row < self.start_row:
            raise ValueError('Non individuata capacità del template dalle convalide del codice procedimento')
        self.code_lists = CodeLists.read(archive)
        self.required_columns, self.required_evidence = self._required_columns()
        self.rules = self._read_consistency_tables()
        self.field_domains = self._domains()
        self.numeric_constraints = self._numeric_constraints()
        info = archive.rows('Info')
        versions = [(r, c) for r, row in info.items() for c, v in row.items() if text(v) == 'Versione']
        self.version = text(info.get(versions[0][0] + 1, {}).get(versions[0][1])) if versions else 'UNKNOWN'
        self.mode = next((text(v) for row in info.values() for v in row.values()
                          if text(v) in {'INSERIMENTO', 'AGGIORNAMENTO'}), 'UNKNOWN')

    def col(self, field: str, occurrence: int = 0) -> str:
        matches = self._columns_by_name.get(normalize_name(field), ())
        if len(matches) <= occurrence:
            raise ValueError(f'Campo template assente: {field} (occorrenza {occurrence + 1})')
        return matches[occurrence]

    def _required_columns(self) -> tuple[set[str], list[dict[str, Any]]]:
        cells = self.archive.cells('PROCEDIMENTO')
        required = {c for c in self.headers if self.archive.font_is_red(cells[f'{c}{self.header_row}'])}
        evidence = [{'COLUMN': c, 'FIELD': self.headers[c], 'SOURCE': 'HEADER_RED_FONT'} for c in sorted(required)]
        # Il template rende rosse molte intestazioni soltanto in modalità INSERIMENTO.
        for cf in self.root.findall('m:conditionalFormatting', NS):
            rules = cf.findall('m:cfRule', NS)
            for ref in cf.get('sqref').split():
                a, r1, b, r2 = range_bounds(ref)
                if r1 != self.header_row or r2 != self.header_row:
                    continue
                for rule in rules:
                    formula = text(rule.findtext('m:formula', namespaces=NS))
                    if '"INSERIMENTO"' not in formula:
                        continue
                    dxfs = self.archive.styles.find('m:dxfs', NS)
                    dxf = dxfs[int(rule.get('dxfId'))] if rule.get('dxfId') else None
                    red = dxf.find('m:font/m:color', NS) if dxf is not None else None
                    if red is None or not red.get('rgb', '').upper().endswith('FF0000'):
                        continue
                    for n in range(a, b + 1):
                        c = col_label(n)
                        if c in self.headers:
                            required.add(c)
                            evidence.append({'COLUMN': c, 'FIELD': self.headers[c],
                                'SOURCE': 'CONDITIONAL_HEADER_INSERTION', 'FORMULA': formula})
        if self.col('Tipo corrente del procedimento') not in required:
            raise ValueError('Tipo corrente del procedimento non identificato come obbligatorio: verificare nuova versione')
        return required, evidence

    def _domains(self) -> dict[str, str]:
        domains = {}
        # Le note sono una fonte esplicita, anche per AF con menu dipendente da AE.
        for row in self.rows.values():
            for c, value in row.items():
                if c not in self.headers:
                    continue
                matches = re.findall(r'\bD_[A-Z_]+\b', text(value))
                if len(set(matches)) == 1 and matches[0] in self.code_lists.lists:
                    domains[c] = matches[0]
        for dv in self.root.findall('m:dataValidations/m:dataValidation', NS):
            formula = text(dv.findtext('m:formula1', namespaces=NS))
            if formula not in self.code_lists.lists:
                continue
            for ref in dv.get('sqref').split():
                a, r1, b, r2 = range_bounds(ref)
                if r2 < self.start_row:
                    continue
                for n in range(a, b + 1):
                    c = col_label(n)
                    if c in self.headers:
                        domains[c] = formula
        return domains

    def _numeric_constraints(self) -> dict[str, list[dict[str, str]]]:
        result: dict[str, list[dict[str, str]]] = {}
        for dv in self.root.findall('m:dataValidations/m:dataValidation', NS):
            if dv.get('type') not in {'whole', 'decimal', 'textLength', 'date'}:
                continue
            rule = {'TYPE': dv.get('type'), 'OPERATOR': dv.get('operator', 'between'),
                    'LOWER': text(dv.findtext('m:formula1', namespaces=NS)),
                    'UPPER': text(dv.findtext('m:formula2', namespaces=NS))}
            for ref in dv.get('sqref').split():
                a, r1, b, r2 = range_bounds(ref)
                if not r1 <= self.start_row <= r2:
                    continue
                for n in range(a, b+1):
                    col = col_label(n)
                    if col in self.headers:
                        result.setdefault(col, []).append(rule)
        return result

    def _read_consistency_tables(self) -> dict[str, dict[str, set[str]]]:
        rows = self.archive.rows('Regole Di Compilazione')
        domains = {'A471': 'TYPE', 'ATTES': 'SCC', 'CmCSC': 'SC', 'CSCA': 'LIMITS'}
        tables = {}
        sc_count = 0
        for r, row in rows.items():
            if normalize_name(row.get('C')) != 'id scelta':
                continue
            values = {c: code(v) for c, v in row.items() if col_number(c) >= 4}
            marker = next((v for v in domains if v in values.values()), None)
            if not marker:
                continue
            name = domains[marker]
            if name == 'SC':
                sc_count += 1
                name = 'SC_SUOLO' if sc_count == 1 else 'SC_FALDA'
            result = {}
            for rr in range(r + 1, max(rows) + 1):
                line = rows.get(rr, {})
                c = code(line.get('B'))
                if c.isdigit() and line.get('C'):
                    result[c] = {v for col, v in values.items() if text(line.get(col)).casefold() == 'x'}
                elif result:
                    break
            if not result:
                raise ValueError(f'Tabella coerenza {name} vuota')
            tables[name] = result
        for expected in ['TYPE', 'SCC', 'SC_SUOLO', 'SC_FALDA', 'LIMITS']:
            if expected not in tables:
                raise ValueError(f'Tabella coerenza {expected} non riconosciuta: verificare template')
        return tables

    def describe(self) -> dict[str, Any]:
        return {'VERSION': self.version, 'MODE': self.mode, 'HEADER_ROW': self.header_row,
                'DATA_START_ROW': self.start_row, 'DATA_END_ROW': self.end_row,
                'REQUIRED_COLUMNS': sorted(self.required_columns, key=col_number),
                'REQUIRED_EVIDENCE': self.required_evidence, 'FIELD_DOMAINS': self.field_domains,
                'DATA_VALIDATION_CONSTRAINTS': self.numeric_constraints,
                'PREEXISTING_TEMPLATE_ISSUES': [
                    'PROCEDIMENTO contiene F9=111094 e Q9=SI: celle dati ripulite nella copia di output.',
                    'Alcune formule di formattazione condizionale sono incoerenti (es. D.9). Sono preservate; la validazione Python è indipendente.',
                    'COMUNI/code list possono riferirsi a una data anteriore al dataset: codici validati contro il template, non contro un elenco ISTAT corrente.']}


def _set_cell_value(cell: Any, value: Any, *, formula_cache: bool = False, date1904: bool = False) -> None:
    for child in list(cell):
        if child.tag in {M + 'v', M + 'is'}:
            cell.remove(child)
    cell.attrib.pop('t', None)
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return
    if isinstance(value, (date, datetime)):
        value = date_serial(value, date1904)
    if isinstance(value, bool):
        cell.set('t', 'b')
        E.SubElement(cell, M + 'v').text = '1' if value else '0'
    elif isinstance(value, (int, float)):
        E.SubElement(cell, M + 'v').text = str(value)
    elif formula_cache:
        cell.set('t', 'str')
        E.SubElement(cell, M + 'v').text = str(value)
    else:
        cell.set('t', 'inlineStr')
        t = E.SubElement(E.SubElement(cell, M + 'is'), M + 't')
        t.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
        t.text = str(value)


def write_mosaico_template(
    template: str | Path, output: str | Path, records: list[dict[str, Any]],
    schema: TemplateSchema | None = None,
) -> dict[str, Any]:
    """Copia tutti i membri ZIP; cambia solo celle dati di PROCEDIMENTO. Non estende convalide oltre capacità."""
    template, output = Path(template), Path(output)
    if template.resolve() == output.resolve():
        raise ValueError('Output template deve essere una copia, non il file originale')
    archive = XlsxArchive(template)
    schema = schema or TemplateSchema(archive)
    if len(records) > schema.end_row - schema.start_row + 1:
        raise ValueError(f'Template capienza {schema.end_row-schema.start_row+1}: richieste {len(records)} righe. Suddividere il SIN in lotti.')
    root = archive.sheet('PROCEDIMENTO')
    cells = archive.cells('PROCEDIMENTO')
    sheet_data = root.find('m:sheetData', NS)
    rows = {int(r.get('r')): r for r in sheet_data}
    id_col = schema.col('Codice del procedimento')
    for ref, cell in cells.items():
        if not len(cell) and cell.get('t') is None:
            continue
        c, r = split_cell(ref)
        if r >= schema.start_row and c == id_col and text(archive.cell_value(cell)):
            raise ValueError(f'Template contiene già un procedimento a {ref}: usare il modello vuoto')
    before_formulas = {
        ref: E.tostring(formula)
        for ref, cell in cells.items()
        if len(cell) and (formula := cell.find(M + 'f')) is not None
    }
    protected_tags = ['dataValidations', 'conditionalFormatting', 'extLst', 'mergeCells', 'sheetProtection']
    controls = {tag: [E.tostring(n) for n in root.findall('m:' + tag, NS)] for tag in protected_tags}
    # Ripulisce i valori nelle colonne di input e conserva la formattazione delle celle vuote.
    for ref, cell in cells.items():
        if not len(cell) and cell.get('t') is None:
            continue
        c, r = split_cell(ref)
        if schema.start_row <= r <= schema.end_row and c in schema.headers and cell.find('m:f', NS) is None:
            _set_cell_value(cell, None)
    for offset, values in enumerate(records):
        row_number = schema.start_row + offset
        for c, value in values.items():
            if c not in schema.headers:
                raise ValueError(f'Colonna non prevista dal template: {c}')
            ref = f'{c}{row_number}'
            cell = cells.get(ref)
            if cell is None:
                cell = E.Element(M + 'c', r=ref)
                prototype = cells.get(f'{c}{schema.start_row}')
                if prototype is not None and prototype.get('s'):
                    cell.set('s', prototype.get('s'))
                row = rows.get(row_number)
                if row is None:
                    raise ValueError(f'Riga preformattata {row_number} assente: verifica template')
                later = next((n for n in row if col_number(split_cell(n.get('r'))[0]) > col_number(c)), None)
                row.insert(row.index(later), cell) if later is not None else row.append(cell)
                cells[ref] = cell
            is_formula = cell.find('m:f', NS) is not None
            _set_cell_value(cell, value, formula_cache=is_formula, date1904=archive.date1904)
    after_formulas = {
        ref: E.tostring(formula)
        for ref, cell in cells.items()
        if len(cell) and (formula := cell.find(M + 'f')) is not None
    }
    if before_formulas != after_formulas:
        raise AssertionError('Le formule sono state modificate')
    for tag in protected_tags:
        if controls[tag] != [E.tostring(n) for n in root.findall('m:' + tag, NS)]:
            raise AssertionError(f'Controlli modificati: {tag}')
    changed_part = archive.sheet_paths['PROCEDIMENTO']
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(template) as zin, ZipFile(output, 'w') as zout:
        for info in zin.infolist():
            content = (E.tostring(root, xml_declaration=True, encoding='UTF-8', standalone=True)
                       if info.filename == changed_part else archive.parts[info.filename])
            zout.writestr(info, content)
    result = XlsxArchive(output)
    changed = [n for n in archive.parts if archive.parts[n] != result.parts[n]]
    if set(archive.parts) != set(result.parts) or changed != [changed_part]:
        raise AssertionError(f'Parti modificate fuori scope: {changed}')
    written_ids = [text(v) for ref, v in result.values('PROCEDIMENTO').items()
                   if split_cell(ref)[0] == id_col and split_cell(ref)[1] >= schema.start_row]
    expected_ids = [text(r[id_col]) for r in records]
    if written_ids != expected_ids:
        raise AssertionError(f'Righe/codici Excel diversi dai procedimenti pronti: {written_ids} != {expected_ids}')
    return {'UNCHANGED_ZIP_PARTS': len(archive.parts) - 1, 'CHANGED_PART': changed_part,
            'FORMULAS_PRESERVED': len(before_formulas), 'EXCEL_PROCEDIMENTI': len(written_ids),
            'CONTROLS_PRESERVED': True}


def write_audit_workbook(path: Path, sheets: dict[str, list[dict[str, Any]]],
                         schemas: dict[str, list[str]] | None = None) -> None:
    """Excel audit separato, senza formule: numeri numerici, booleani e testo non eseguibile."""
    content_types = E.Element('Types', xmlns='http://schemas.openxmlformats.org/package/2006/content-types')
    for ext, ct in [('rels', 'application/vnd.openxmlformats-package.relationships+xml'), ('xml', 'application/xml')]:
        E.SubElement(content_types, 'Default', Extension=ext, ContentType=ct)
    E.SubElement(content_types, 'Override', PartName='/xl/workbook.xml', ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml')
    E.SubElement(content_types, 'Override', PartName='/xl/styles.xml', ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml')
    wb = E.Element(M + 'workbook', nsmap={None: NS['m'], 'r': NS['r']})
    sw = E.SubElement(wb, M + 'sheets')
    relns = 'http://schemas.openxmlformats.org/package/2006/relationships'
    rels = E.Element('Relationships', xmlns=relns)
    rootrels = E.Element('Relationships', xmlns=relns)
    E.SubElement(rootrels, 'Relationship', Id='rId1', Type=NS['r'] + '/officeDocument', Target='xl/workbook.xml')
    styles = ('<?xml version="1.0" encoding="UTF-8"?><styleSheet xmlns="' + NS['m'] + '">'
        '<numFmts count="3"><numFmt numFmtId="164" formatCode="0.0"/><numFmt numFmtId="165" formatCode="0.000000"/><numFmt numFmtId="166" formatCode="0.0%"/></numFmts>'
        '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><color rgb="FFFFFFFF"/><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF244C60"/><bgColor indexed="64"/></patternFill></fill></fills>'
        '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
        '<cellXfs count="8"><xf xfId="0"/><xf xfId="0" fontId="1" fillId="2" applyFont="1" applyFill="1"><alignment wrapText="1" vertical="center" horizontal="center"/></xf><xf xfId="0"><alignment wrapText="1" vertical="center"/></xf><xf xfId="0" numFmtId="164" applyNumberFormat="1"><alignment vertical="center"/></xf><xf xfId="0" numFmtId="1" applyNumberFormat="1"/><xf xfId="0" numFmtId="165" applyNumberFormat="1"/><xf xfId="0" numFmtId="2" applyNumberFormat="1"/><xf xfId="0" numFmtId="166" applyNumberFormat="1"/></cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, 'w', ZIP_DEFLATED) as z:
        for i, (name, records) in enumerate(sheets.items(), 1):
            if len(name) > 31:
                raise ValueError(f'Nome foglio audit troppo lungo: {name}')
            E.SubElement(sw, M + 'sheet', name=name, sheetId=str(i), attrib={'{' + NS['r'] + '}id': f'rId{i}'})
            E.SubElement(rels, 'Relationship', Id=f'rId{i}', Type=NS['r'] + '/worksheet', Target=f'worksheets/sheet{i}.xml')
            E.SubElement(content_types, 'Override', PartName=f'/xl/worksheets/sheet{i}.xml', ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml')
            columns = (schemas or {}).get(name) or list(dict.fromkeys(c for r in records for c in r)) or ['Nessun record']
            root = E.Element(M + 'worksheet', nsmap={None: NS['m']})
            views = E.SubElement(root, M + 'sheetViews')
            view = E.SubElement(views, M + 'sheetView', workbookViewId='0', showGridLines='0')
            E.SubElement(view, M + 'pane', ySplit='1', topLeftCell='A2', activePane='bottomLeft', state='frozen')
            widths = E.SubElement(root, M + 'cols')
            column_widths = []
            for j, c in enumerate(columns, 1):
                samples = [len(str(r.get(c, ''))) for r in records[:200]
                           if not isinstance(r.get(c), (dict, list, tuple))]
                width = min(80 if name == 'Riepilogo' else 64, max([16, len(c) + 2] + [n + 2 for n in samples]))
                column_widths.append(width)
                E.SubElement(widths, M + 'col', min=str(j), max=str(j), width=str(width), customWidth='1')
            data = E.SubElement(root, M + 'sheetData')
            for r, vals in enumerate([dict(zip(columns, columns))] + records, 1):
                row = E.SubElement(data, M + 'row', r=str(r))
                if r == 1:
                    row.set('ht', '32')
                    row.set('customHeight', '1')
                else:
                    lines = max(max(1, math.ceil(len(str(vals.get(c, ''))) / max(1, column_widths[j]-1))) for j,c in enumerate(columns))
                    row.set('ht', str(max(17, lines*16)))
                    row.set('customHeight', '1')
                for j, c in enumerate(columns, 1):
                    cell = E.SubElement(row, M + 'c', r=f'{col_label(j)}{r}', s='1' if r == 1 else '2')
                    v = vals.get(c)
                    if isinstance(v, (list, dict, tuple)):
                        v = dumps(v)
                    if hasattr(v, 'item'):
                        v = v.item()
                    if r > 1 and isinstance(v, (int, float)) and not isinstance(v, bool):
                        if c == 'Percentuale':
                            cell.set('s', '7')
                        elif c == 'PERCENTUALE' or c.startswith('PCT_'):
                            cell.set('s','3')
                        elif c in {'IOU','NOME_SIMILARITY'}:
                            cell.set('s','5')
                        elif c in {'N','DENOMINATORE_N','MAPPING_CASE'} or c.startswith(('N_', 'ORIGINAL_', 'DISTINCT_', 'REJECTED_', 'REPAIRED_', 'ANALYSIS_POLYGON_', 'INCOMPLETE_')):
                            cell.set('s','4')
                        elif c.startswith('AREA_'):
                            cell.set('s','6')
                    if isinstance(v, str) and len(v) > 32767:
                        # La tabella nel GeoPackage conserva il valore intero, senza limite Excel.
                        v = v[:32000] + ' [VALORE OLTRE LIMITE CELLA EXCEL: CONSULTARE LA TABELLA COMPLETA NEL GEOPACKAGE DI AUDIT]'
                    _set_cell_value(cell, v)
            if records:
                E.SubElement(root, M + 'autoFilter', ref=f'A1:{col_label(len(columns))}{len(records)+1}')
            z.writestr(f'xl/worksheets/sheet{i}.xml', E.tostring(root, xml_declaration=True, encoding='UTF-8'))
        E.SubElement(rels, 'Relationship', Id=f'rId{len(sheets)+1}', Type=NS['r'] + '/styles', Target='styles.xml')
        z.writestr('[Content_Types].xml', E.tostring(content_types))
        z.writestr('_rels/.rels', E.tostring(rootrels))
        z.writestr('xl/workbook.xml', E.tostring(wb, xml_declaration=True, encoding='UTF-8'))
        z.writestr('xl/_rels/workbook.xml.rels', E.tostring(rels))
        z.writestr('xl/styles.xml', styles)
