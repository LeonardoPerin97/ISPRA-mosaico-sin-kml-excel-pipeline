import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mosaico_sin.mapping import MappingReference
from mosaico_sin.xlsx_io import write_audit_workbook
from sin_kml_excel import analisi, cli
from sin_kml_excel.esportazione import tabelle_audit
from sin_kml_excel.modello_riepilogo import MODELLO_SINTETICO
from sin_kml_excel.riepilogo import tabelle_sintetiche


@pytest.fixture
def progetto_sintetico(tmp_path):
    root = Path(__file__).resolve().parents[1]
    settings = json.loads((root / 'configs/impostazioni.example.json').read_text(encoding='utf-8'))
    dataset = json.loads((root / 'configs/datasets.example.json').read_text(encoding='utf-8'))[0]
    return tmp_path, settings, dataset


def test_sin_con_excel_di_sola_intestazione(progetto_sintetico, monkeypatch):
    root, settings, dataset = progetto_sintetico
    write_audit_workbook(root / dataset['excel'], {'Aree': []}, {'Aree': ['ID', 'Nome']})
    (root / dataset['kml']).write_text('''<kml xmlns="http://www.opengis.net/kml/2.2">
<Document><Placemark><ExtendedData><Data name="id"><value>001</value></Data></ExtendedData>
</Placemark></Document></kml>''', encoding='utf-8')
    monkeypatch.setattr(analisi, 'read_sin_defaults', lambda *_: {})

    result = analisi.analizza_sin(
        root, settings, [dataset], SimpleNamespace(code_lists=None), MappingReference({}, {}),
        None, root / 'outputs/test',
    )
    summary = result['riepilogo']
    assert summary['RIGHE_EXCEL'] == summary['ESPORTABILI_MOSAICO'] == 0
    assert summary['AREE_KML'] == summary['AREE_SENZA_RIGA_EXCEL'] == 1
    assert result['kml'].ESITO_ID.tolist() == ['NESSUNA_RIGA_EXCEL']
    tabelle_sintetiche(summary, tabelle_audit(result))


def test_input_mancanti_segnalati_prima_dell_output(progetto_sintetico, monkeypatch):
    root, settings, dataset = progetto_sintetico
    altri = dict(dataset, sin='Altro SIN', dataset='Altro', kml='data/non_selezionato.kml')
    monkeypatch.setattr(cli, 'carica_progetto', lambda _: (root, settings, [dataset, altri], None, None))
    output = root / 'outputs/test'
    with pytest.raises(FileNotFoundError) as error:
        cli.esegui(root, sin=[dataset['dataset']], output=output)
    message = str(error.value)
    assert 'Confini comunali' in message and 'KML' in message and 'EXCEL' in message
    assert 'Altro SIN' not in message
    assert not output.exists()


@pytest.mark.parametrize('fase', ['confini', 'analisi'])
def test_stato_dopo_un_errore(progetto_sintetico, monkeypatch, fase):
    root, settings, dataset = progetto_sintetico
    for name in (settings['tabella_sin'], settings['comuni'], dataset['excel'], dataset['kml'], MODELLO_SINTETICO):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    monkeypatch.setattr(cli, 'carica_progetto', lambda _: (root, settings, [dataset], None, None))

    def errore(*_):
        raise ValueError('Input illeggibile')

    output = root / 'outputs/test'
    if fase == 'confini':
        monkeypatch.setattr(cli, 'Comuni', errore)
    else:
        monkeypatch.setattr(cli, 'Comuni', lambda *_: None)
        monkeypatch.setattr(cli, 'analizza_sin', errore)

    with pytest.raises(ValueError, match='Input illeggibile'):
        cli.esegui(root, output=output)
    if fase == 'confini':
        assert not output.exists()
    else:
        assert (output / 'STATO.txt').read_text(encoding='utf-8').startswith('FALLITA')
