from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .utils import normalize_name, text
from .xlsx_io import XlsxArchive, excel_date


def read_sin_defaults(path: str | Path, sin: str, aliases: dict[str, str] | None = None) -> dict[str, Any]:
    archive = XlsxArchive(path)
    aliases = {normalize_name(k): normalize_name(v) for k, v in (aliases or {}).items()}
    target = aliases.get(normalize_name(sin), normalize_name(sin))
    candidates = []
    for sheet in archive.sheet_paths:
        rows = archive.rows(sheet)
        header_rows = [r for r, row in rows.items() if any(normalize_name(v) == 'identificativo sin' for v in row.values())]
        for hr in header_rows:
            h = rows[hr]
            id_col = next(c for c, v in h.items() if normalize_name(v) == 'identificativo sin')
            name_cols = [c for c, v in h.items() if normalize_name(v) in {'denoominazione sin', 'denominazione sin', 'codice sin attuale'}]
            for r, row in rows.items():
                if r <= hr or not text(row.get(id_col)):
                    continue
                if target not in {normalize_name(row.get(c)) for c in name_cols + [id_col]}:
                    continue
                result = {}
                source_cells = {}
                cells = archive.cells(sheet)
                for col, label in h.items():
                    value = row.get(col)
                    if normalize_name(label) in {'arpa appa competente', 'autorita competente', 'data di attivazione', 'motivo inserimento', 'codice sin attuale'}:
                        if normalize_name(label) == 'data di attivazione' and value is not None:
                            cell = cells.get(f'{col}{r}')
                            if isinstance(value, (int, float)) and archive.is_date_cell(cell):
                                value = excel_date(value, archive.date1904).date()
                            elif isinstance(value, str):
                                try:
                                    value = date.fromisoformat(value)
                                except ValueError:
                                    try:
                                        value = datetime.strptime(value, '%d/%m/%Y').date()
                                    except ValueError as exc:
                                        raise ValueError(f'Data SIN non interpretabile in {sheet}!{col}{r}: {value}') from exc
                            elif not isinstance(value, (date, datetime)):
                                raise ValueError(f'Data SIN numerica senza formato data: {sheet}!{col}{r}')
                        result[text(label)] = value
                        source_cells[text(label)] = f'{sheet}!{col}{r}'
                notes = [text(v) for c, v in h.items() if c not in source_cells and len(text(v)) > 150]
                row_notes = [text(v) for c, v in row.items() if c not in [id_col, *name_cols]
                             and re.search(r'verific|\?|commissari|funzione dell', text(v), re.I)]
                # Eccezioni esplicitamente nominate nelle note generali del file allegato.
                specific_tokens = ['cengio', 'pieve', 'cogoleto', 'tito', 'crotone']
                # Usa la denominazione trovata anche quando l'utente cerca con un codice numerico.
                sin_display = ' '.join(text(row.get(c)) for c in name_cols)
                specific = [n for n in notes if any(t in normalize_name(sin_display) and t in normalize_name(n) for t in specific_tokens)]
                result.update(SIN_IDENTIFIER=text(row[id_col]), SIN_SOURCE_SHEET=sheet, SIN_SOURCE_ROW=r,
                    SIN_SOURCE_CELLS=source_cells, SIN_GENERAL_NOTES=notes, SIN_ROW_NOTES=row_notes,
                    SIN_SPECIFIC_NOTES=specific,
                    SIN_INFO_REQUIRES_REVIEW=bool(notes or row_notes or specific),
                    SIN_HAS_SPECIFIC_EXCEPTION=bool(row_notes or specific),
                    SIN_TABLE_VERSION_NOTE=[text(v) for rr, values in rows.items() if rr < hr
                                            for v in values.values() if 'versione' in text(v).casefold()])
                candidates.append(result)
    if len(candidates) != 1:
        raise ValueError(f'SIN {sin!r}: attesa una corrispondenza esatta, trovate {len(candidates)}. Specificare identificativo completo o sin_aliases.')
    return candidates[0]
