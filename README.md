# Pipeline SIN KML–Excel per MOSAICO

La pipeline abbina per ID i perimetri KML e le righe Excel di ciascun sito di interesse nazionale (SIN). Valuta i codici ITER di suolo e falda, attribuisce i Comuni sulla base delle intersezioni e prepara i file MOSAICO per i record che superano i controlli. L'elaborazione avviene in locale.

## Installazione e test

Usare Python 3.11 o 3.12. Dalla cartella del progetto, su Windows con PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-test.txt
.\.venv\Scripts\python.exe -m pytest -q
```

Su Linux o macOS usare `python3 -m venv .venv` e `.venv/bin/python` nei comandi successivi. Per la sola elaborazione è sufficiente `requirements.txt`. I test usano dati sintetici.

## File inclusi e input operativi

Il progetto include il codice, le configurazioni di esempio, le tabelle di mapping e il modello vuoto usato per il riepilogo generale sintetico. [Modello di riepilogo sintetico](reference_inputs/Modello_riepilogo_generale_sintetico.xlsx)

Preparare questi file locali prima di avviare l'elaborazione.

| Posizione | Contenuto |
| --- | --- |
| `configs/datasets.json` | Registro dei dataset. Copiare `configs/datasets.example.json` e indicare SIN, percorso del KML e dell'Excel e provenienza del KML |
| `configs/impostazioni.json` | Copia locale di `configs/impostazioni.example.json` con percorsi e impostazioni verificati per il proprio dataset |
| `data/` | Excel e KML dei dataset, nei percorsi indicati in `configs/datasets.json` |
| `data/comuni/` | Shapefile dei confini comunali con `.shp`, `.dbf`, `.prj` e gli eventuali `.shx` e `.cpg`. La configurazione prevede i campi `istat_comu` e `nome_comun` |
| `reference_inputs/TemplateTrasmissioneDati_v5.4_SIN.xlsx` | Template MOSAICO originale per compilare il file di trasmissione. Copiarlo dal pacchetto operativo senza modificarne la struttura |
| `reference_inputs/Tabella_SIN_per_MOSAICO.xlsx` | Anagrafica amministrativa dei SIN, per compilare campi come autorità competente e codice SIN |

Per riprodurre un'elaborazione esistente, copiare questi file dal pacchetto operativo nelle posizioni originali. Il template di trasmissione originale contiene un collegamento Excel a un file locale di origine. La pipeline usa le liste di codici presenti nel template. Il `.gitignore` esclude gli input della tabella e la cartella `outputs/`.

## Mapping MASE–MOSAICO

| Posizione | Contenuto |
| --- | --- |
| `src/mosaico_sin/reference/` | Il codice legge `mase_single.csv` per singola matrice e `mase_pairs.csv` per coppie ordinate suolo–falda. `reference_metadata.json` documenta fonte e pagine. [Tabelle di riferimento](src/mosaico_sin/reference/) |
| `docs/mappatura_codici/` | Tabelle delle corrispondenze singole e delle coppie, con lo script che genera il PDF delle corrispondenze singole. [Prospetti di mapping](docs/mappatura_codici/) |
| `Proposte_coppie_ITER_assenti` | CSV e foglio Excel con motivazioni, verifiche richieste e frequenze aggregate. Il dettaglio delle occorrenze per singolo SIN è conservato nella copia operativa. [Proposte di mapping](docs/mappatura_codici/Proposte_coppie_ITER_assenti.xlsx) |

Il codice applica le regole dei CSV di riferimento. Le proposte per le coppie assenti servono alla revisione e richiedono validazione prima di essere aggiunte al riferimento.

## Esecuzione

```powershell
.\.venv\Scripts\python.exe esegui.py --sin "Nome SIN" --output outputs/verifica
```

Usare un nome SIN o dataset registrato in `configs/datasets.json`. Omettere `--sin` per elaborare tutti i SIN. Con `--output` si può indicare una nuova directory, ad esempio `outputs/verifica`.

La pipeline verifica la presenza degli input selezionati e carica i confini comunali prima di aprire la cartella di output. Un Excel con le intestazioni richieste e senza righe dati viene elaborato con conteggio zero. I conteggi della singola elaborazione sono riportati nei riepiloghi generati.

| Output | Contenuto |
| --- | --- |
| `Riepilogo_generale.xlsx` | Conteggi, abbinamenti, esiti del mapping, attribuzioni comunali e fonti |
| `Riepilogo_generale_sintetico.xlsx` | Indicatori principali per SIN |
| `Riepilogo_SIN.xlsx`, `REPORT_SIN.txt` e `csv/` | Controlli e motivi di esclusione per SIN |
| `MOSAICO_compilato.xlsx`, shapefile e GeoPackage | Record che superano i controlli, con ID coerenti nei tre formati |
| `STATO.txt` e `manifest.json` | Stato generale e impronte dei file. Usare l'output dell'esecuzione completata |

Controllo dei file prodotti:

```powershell
.\.venv\Scripts\python.exe tools/verifica_output.py --cartella outputs/verifica
```

Per l'esplorazione in Jupyter, installare `requirements-notebook.txt` e aprire `SIN_KML_EXCEL_passo_passo.ipynb` dalla cartella del progetto. La guida descrive i moduli, le regole di attribuzione comunale e il significato dei report. [Guida passo passo](docs/GUIDA_PASSO_PASSO.md)
