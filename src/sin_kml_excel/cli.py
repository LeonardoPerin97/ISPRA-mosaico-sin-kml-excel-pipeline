from collections import defaultdict, Counter
from datetime import datetime
from pathlib import Path
import argparse
import json
from mosaico_sin.utils import json_value, sha256
from mosaico_sin.xlsx_io import write_audit_workbook
from .analisi import carica_progetto, crea_config, analizza_sin
from .territorio import Comuni
from .esportazione import (COLONNE_COMUNI, COLONNE_INTERSEZIONI, SCHEDA_COMUNI, SCHEDA_INTERSEZIONI,
    slug, prepara_output, scrivi_csv, verifica_excel, pulisci_job)
from .riepilogo import (COLONNE_DETTAGLIO, SCHEDA_DETTAGLIO, SCHEDA_ESITI,
    FILE_SINTETICO, SCHEDE_SINTETICHE, tabelle_sintetiche)
from .modello_riepilogo import MODELLO_SINTETICO, scrivi_riepilogo_sintetico


def esegui(root, sin=None, output=None, backend='native'):
    root, settings, datasets, schema, reference = carica_progetto(root)
    grouped = defaultdict(list)
    for spec in datasets:
        if sin is None or spec['sin'] in sin or spec['dataset'] in sin:
            grouped[spec['sin']].append(spec)
    if not grouped:
        raise ValueError('Nessun SIN selezionato. Usare il nome completo oppure il nome del dataset configurato')
    # Un filtro su Brescia1 seleziona entrambi i dataset del medesimo SIN.
    grouped = {s: [d for d in datasets if d['sin'] == s] for s in grouped}
    target = Path(output).resolve() if output else root / 'outputs' / datetime.now().strftime('%Y%m%d_%H%M%S')
    primo_sin, prime_fonti = next(iter(grouped.items()))
    cfg = crea_config(root, settings, primo_sin, target, root / prime_fonti[0]['kml'])
    richiesti = [('Tabella SIN', cfg.tabella_sin), ('Confini comunali', cfg.comuni.file)]
    if backend == 'native':
        richiesti.append(('Modello di riepilogo', root / MODELLO_SINTETICO))
    if cfg.record_overrides_csv:
        richiesti.append(('Integrazioni CSV', cfg.record_overrides_csv))
    for specs in grouped.values():
        for spec in specs:
            for role in ('excel', 'kml'):
                richiesti.append((f"{spec['sin']} / {spec['dataset']} / {role.upper()}", root / spec[role]))
    mancanti = [f'{label}: {path}' for label, path in richiesti if not path.is_file()]
    if mancanti:
        raise FileNotFoundError('Input mancanti:\n' + '\n'.join(mancanti))
    comuni = Comuni(cfg)
    target.mkdir(parents=True, exist_ok=False)
    try:
        (target / 'STATO.txt').write_text('IN CORSO\n', encoding='utf-8')
        jobs, summaries, by_dataset, mapping_reasons, exclusion_reasons, sources = [], [], [], [], [], []
        synthetic_sheets = {name: [] for name in SCHEDE_SINTETICHE}
        for i, (name, specs) in enumerate(grouped.items(), 1):
            print(f'[{i}/{len(grouped)}] {name}', flush=True)
            folder = target / slug(name)
            r = analizza_sin(root, settings, specs, schema, reference, comuni, folder)
            job = prepara_output(r, folder, backend)
            jobs.append(job)
            for sheet, rows in tabelle_sintetiche(r['riepilogo'], job['sheets']).items():
                synthetic_sheets[sheet].extend(rows)
            summaries.append(r['riepilogo'])
            for spec in specs:
                ex = r['excel'][r['excel'].DATASET.eq(spec['dataset'])]
                km = r['kml'][r['kml'].DATASET.eq(spec['dataset'])] if 'DATASET' in r['kml'] else r['kml']
                by_dataset.append({'SIN': name, 'Dataset': spec['dataset'], 'KML': len(km), 'Excel': len(ex),
                    'Aree con Excel': int(km.COLLEGATA.sum()), 'Excel con area': int(ex.COLLEGATA.sum()),
                    'Excel con ITER': int(ex.ITER_ALMENO_UNO.sum()), 'Esportabili': int(ex.ESPORTABILE.eq(True).sum())})
                for role in ['excel', 'kml']:
                    path = root / spec[role]
                    sources.append({'SIN': name, 'Dataset': spec['dataset'], 'Tipo': role, 'Percorso': spec[role],
                        'SHA256': sha256(path), 'Byte': path.stat().st_size,
                        'Provenienza': spec['provenienza_kml'] if role == 'kml' else 'NUOVO_ARCHIVIO'})
            eligible = r['excel'][r['excel'].COLLEGATA & r['excel'].ITER_ALMENO_UNO]
            mapping_reasons.extend({'SIN': name, 'Motivo': k, 'N': int(n)} for k, n in eligible.MOTIVO_MAPPING.value_counts().items())
            exclusion_reasons.extend({'SIN': name, 'Primo motivo': k, 'N': int(n)} for k, n in r['excel'].PRIMO_MOTIVO_ESCLUSIONE.value_counts().items())
            print(f"  KML {len(r['kml'])}; Excel {len(r['excel'])}; esportabili {len(r['righe_template'])}", flush=True)
        ids = [x for job in jobs for x in job['expected_ids']]
        duplicates = [x for x, n in Counter(ids).items() if n > 1]
        if duplicates:
            raise ValueError(f'ID esportati ripetuti tra SIN: {duplicates}. Risolvere prima del caricamento')
        esiti = {sheet: [row for job in jobs for row in job['sheets'][sheet]]
            for sheet in (SCHEDA_ESITI, SCHEDA_DETTAGLIO)}
        riepilogo_excel = [{k: v for k, v in row.items() if k != 'PROVENIENZA_KML'} for row in summaries]
        global_sheets = {'Riepilogo SIN': riepilogo_excel, **esiti, 'Dataset': by_dataset, 'Motivi mapping': mapping_reasons,
            'Motivi esclusione': exclusion_reasons, 'Fonti': sources}
        for sheet in (SCHEDA_COMUNI, SCHEDA_INTERSEZIONI):
            global_sheets[sheet] = [row for job in jobs for row in job['sheets'][sheet]]
        scrivi_csv(target / 'Riepilogo_generale.csv', summaries)
        synthetic_sheets = {sheet: sorted(rows, key=lambda r: r['SIN']) for sheet, rows in synthetic_sheets.items()}
        if backend == 'native':
            write_audit_workbook(target / 'Riepilogo_generale.xlsx', global_sheets,
                schemas={SCHEDA_DETTAGLIO: COLONNE_DETTAGLIO, SCHEDA_COMUNI: COLONNE_COMUNI,
                         SCHEDA_INTERSEZIONI: COLONNE_INTERSEZIONI})
            scrivi_riepilogo_sintetico(root / MODELLO_SINTETICO, target / FILE_SINTETICO,
                                      synthetic_sheets)
        all_jobs = {'root_output': str(target), 'jobs': jobs, 'global_sheets': pulisci_job(global_sheets),
            'synthetic_sheets': pulisci_job(synthetic_sheets)}
        (target / 'esportazioni.json').write_text(json.dumps(all_jobs, ensure_ascii=False, indent=2), encoding='utf-8')
        if backend == 'native':
            finalizza(target)
        return target
    except (Exception, KeyboardInterrupt):
        (target / 'STATO.txt').write_text(
            'FALLITA: vedere errore a terminale. Non usare output parziali.\n', encoding='utf-8'
        )
        raise


def finalizza(output):
    target = Path(output)
    data = json.loads((target / 'esportazioni.json').read_text(encoding='utf-8'))
    from mosaico_sin.xlsx_io import TemplateSchema, XlsxArchive
    schemas = {}
    for job in data['jobs']:
        if job['template'] not in schemas:
            schemas[job['template']] = TemplateSchema(XlsxArchive(job['template']))
        schema = schemas[job['template']]
        checks = verifica_excel(job, schema)
        folder = Path(job['folder'])
        (folder / 'controlli_finali.json').write_text(json.dumps(checks, indent=2))
        (folder / 'STATO.txt').write_text('COMPLETATA - controlli finali superati\n')
    manifest = {'STATO': 'COMPLETATA', 'N_SIN': len(data['jobs']), 'N_DATASET': len(data['global_sheets']['Dataset']),
        'N_ESPORTATI': sum(len(j['expected_ids']) for j in data['jobs']),
        'CONTROLLI_FINALI_SUPERATI': True, 'FONTI': data['global_sheets']['Fonti']}
    project = Path(data['jobs'][0]['template']).parent.parent
    references = list((project / 'reference_inputs').glob('*')) + list((project / 'src/mosaico_sin/reference').glob('*'))
    references += [p for p in (project / 'data/comuni').glob('*') if p.is_file()
        and not p.name.startswith('.') and p.suffix.lower() in {'.shp', '.shx', '.dbf', '.prj', '.cpg', '.sbn', '.sbx', '.txt'}]
    manifest['RIFERIMENTI'] = [{'Percorso': str(p.relative_to(project)), 'SHA256': sha256(p)} for p in references if p.is_file()]
    manifest['FILE_OUTPUT'] = {str(p.relative_to(target)): sha256(p) for p in target.rglob('*')
        if p.is_file() and not any(x.startswith('.') for x in p.relative_to(target).parts)
        and '.tmp.' not in p.name and not p.name.endswith('.tmp')
        and p.name not in ['manifest.json', 'STATO.txt', 'esportazioni.json', 'dati_esportazione.json']}
    (target / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    (target / 'STATO.txt').write_text('COMPLETATA - controlli finali superati\n')


def main():
    parser = argparse.ArgumentParser(description='SIN: KML + Excel -> conteggi, mapping ITER e template MOSAICO')
    parser.add_argument('--progetto', default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument('--sin', nargs='+', help='Nomi SIN completi oppure nomi dataset. Omettere per elaborarli tutti')
    parser.add_argument('--output', help='Nuova directory di output; non deve esistere')
    parser.add_argument('--solo-prepara-excel', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    target = esegui(args.progetto, args.sin, args.output, 'artifact' if args.solo_prepara_excel else 'native')
    print('Risultati:', target)
