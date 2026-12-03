from zipfile import ZipFile

import pandas as pd
import pytest

from mosaico_sin.mapping import MappingReference, map_mase_pair_to_mosaico
from mosaico_sin.xlsx_io import CodeLists, M, NS, write_audit_workbook
from sin_kml_excel.lettura import collega, leggi_excel, leggi_kml, normalizza_id, risolvi_alias
from lxml import etree

def test_id_zero_e_zeri_iniziali():
    assert normalizza_id(123.0) == '123'
    assert normalizza_id('123.0') == '123'
    assert normalizza_id('00123') == '00123'
    assert normalizza_id(0) == '0'
    assert normalizza_id(None) == ''


def test_alias_concordanti_vuoti_e_conflitti():
    assert risolvi_alias({'a': '0', 'b': None}, ['a', 'b']) == ('0', False, ['0'])
    assert risolvi_alias({'a': '2', 'b': 2.0}, ['a', 'b']) == ('2', False, ['2'])
    value, conflict, raw = risolvi_alias({'a': '3', 'b': '4'}, ['a', 'b'])
    assert value == '' and conflict and raw == ['3', '4']


def test_join_non_moltiplica_righe_e_non_collega_id_vuoti():
    excel = pd.DataFrame({'ID': ['a', 'a', '', 'z'], 'ITER_ALMENO_UNO': [True, False, True, False]})
    kml = pd.DataFrame({'ID': ['a', 'a', '', 'x']})
    ex, km = collega(excel, kml)
    assert len(ex) == len(km) == 4
    assert ex.N_AREE_KML.tolist() == [2, 2, 0, 0]
    assert km.N_RIGHE_EXCEL.tolist() == [2, 2, 0, 0]
    assert not ex.COLLEGAMENTO_UNIVOCO.any()
    assert km.COLLEGATA_CON_ITER.tolist() == [True, True, False, False]


def test_excel_con_dimensioni_dichiarate_errate(tmp_path):
    origine = tmp_path / 'origine.xlsx'
    path = tmp_path / 'aree.xlsx'
    write_audit_workbook(origine, {'Aree': [
        {'id': '001', 'Nome': 'Area A', 'Iter Suolo': '0'},
        {'id': '002', 'Nome': 'Area B', 'Iter Suolo': None},
    ]})
    foglio = 'xl/worksheets/sheet1.xml'
    with ZipFile(origine) as input_zip, ZipFile(path, 'w') as output_zip:
        for name in input_zip.namelist():
            content = input_zip.read(name)
            if name == foglio:
                sheet = etree.fromstring(content)
                dimension = etree.Element(M + 'dimension', ref='A1:A1')
                sheet.insert(0, dimension)
                content = etree.tostring(sheet, encoding='utf-8')
            output_zip.writestr(name, content)

    with ZipFile(path) as output_zip:
        sheet = etree.fromstring(output_zip.read(foglio))
        assert sheet.find('m:dimension', NS).get('ref') == 'A1:A1'
    frame = leggi_excel(path, 'Demo', 'SIN dimostrativo')
    assert frame.ID.tolist() == ['001', '002']
    assert frame.RIGA_EXCEL.tolist() == [2, 3]
    assert frame.ITER_ALMENO_UNO.tolist() == [True, False]


def test_excel_normalizza_le_intestazioni_usate_dalla_pipeline(tmp_path):
    path = tmp_path / 'aree.xlsx'
    write_audit_workbook(path, {'Aree': [{
        '  ID  ': '001', 'nome': 'Area A', 'ITER  SUOLO': '0',
        'iter falda': '1', 'pub priv': '2', 'Nota utente': 'Descrizione',
    }]})
    row = leggi_excel(path, 'Demo', 'SIN dimostrativo').iloc[0]
    assert (row.ID, row.NOME_EXCEL, row.ITER_SUOLO, row.ITER_FALDA, row.PUB_PRIV) == (
        '001', 'Area A', '0', '1', '2'
    )
    assert row['Nota utente'] == 'Descrizione'


def test_excel_segnala_le_intestazioni_ambigue(tmp_path):
    path = tmp_path / 'aree.xlsx'
    write_audit_workbook(path, {'Aree': []}, {'Aree': ['id', 'ID', 'Nome']})
    with pytest.raises(ValueError, match=r"Aree.*riga 1.*intestazioni duplicate.*id"):
        leggi_excel(path, 'Demo', 'SIN dimostrativo')


def test_kml_vuoto_e_codifica(tmp_path):
    empty_file = tmp_path / 'vuoto.kml'
    empty_file.write_text('<kml xmlns="http://www.opengis.net/kml/2.2"><Document/></kml>', encoding='utf-8')
    empty = leggi_kml(empty_file, 'Demo', 'SIN dimostrativo', 'NUOVO_ARCHIVIO')
    assert empty.empty and empty.crs.to_epsg() == 4326

    path = tmp_path / 'aree.kml'
    path.write_bytes('''<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark>
<ExtendedData>
<Data name="id"><value>001</value></Data>
<Data name="nomeArea"><value>Area caffè</value></Data>
</ExtendedData>
<Polygon><outerBoundaryIs><LinearRing>
<coordinates>1,1 2,1 2,2 1,1</coordinates>
</LinearRing></outerBoundaryIs></Polygon>
</Placemark></Document></kml>'''.encode('cp1252'))
    frame = leggi_kml(path, 'Demo', 'SIN dimostrativo', 'NUOVO_ARCHIVIO')
    assert frame.ID.tolist() == ['001']
    assert frame.NOME_KML.tolist() == ['Area caffè']
    assert frame['_ENCODING_RECOVERED'].all()
    assert frame.geometry.is_valid.all()


def test_mapping_conserva_ordine_coppie_e_non_inventa_matrici():
    diretto = {
        'CASE': '1', 'SCP_OPTIONS': 'P1', 'SCC_OPTIONS': 'C1',
        'PROPOSED_SCP': '', 'PROPOSED_SCC': '', 'REFERENCE_REVIEW': '0',
        'NOTE': 'Corrispondenza sintetica', 'PAGE': '1',
    }
    proposta = {**diretto, 'CASE': '3', 'SCP_OPTIONS': 'P1|P2', 'PROPOSED_SCP': 'P1'}
    reference = MappingReference({}, {('', ''): diretto, ('A', 'B'): diretto, ('C', 'D'): proposta})
    liste = CodeLists({'D_STATO_PROC': {'P1': 'Fase 1'}, 'D_STATO_CONT': {'C1': 'Stato 1'}}, {})

    def m(a, b):
        return map_mase_pair_to_mosaico(a, b, reference, liste)

    assert m('0', '0')['MASE_MAPPING_READY']
    assert not m('', '')['MASE_MAPPING_READY']
    assert not m('A', '')['MASE_MAPPING_READY']
    assert m('A', 'B')['MASE_MAPPING_READY']
    assert not m('B', 'A')['MASE_MAPPING_READY']
    assert m('C', 'D')['MAPPING_CASE'] == 3 and not m('C', 'D')['MASE_MAPPING_READY']
