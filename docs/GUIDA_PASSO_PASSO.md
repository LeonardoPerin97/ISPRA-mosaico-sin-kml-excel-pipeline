# Guida al progetto SIN: dal KML e dall'Excel ai file MOSAICO

## 1. Che cosa fa questa versione

La vecchia pipeline riceveva una geometria principale, per esempio uno shapefile, e cercava di associarla alle aree KML. In questa versione la geometria da esportare è direttamente quella del KML. L'Excel fornisce gli attributi e i codici ITER. Il passaggio centrale è quindi un collegamento per ID all'interno dello stesso SIN.

Le due domande finali rimangono distinte:

1. **Il record è mappabile?** La coppia ordinata ITER suolo/falda consente di assegnare uno stato del procedimento e uno stato della contaminazione MOSAICO secondo i riferimenti e le politiche configurate.
2. **Il record è esportabile?** Oltre al mapping, ha una sola area e una sola riga Excel per quell'ID, una geometria valida, tutti i campi obbligatori e valori coerenti con il template.

## 2. I file di ingresso e la loro provenienza

Il progetto include le tabelle di mapping e il modello vuoto del riepilogo generale sintetico. Per l'elaborazione occorre aggiungere i KML, gli Excel sorgente, i confini comunali, il template di trasmissione, l'anagrafica SIN e le configurazioni operative. [Posizioni dei file](../README.md#file-inclusi-e-input-operativi)

Lo shapefile in `data/comuni` serve per derivare i codici ISTAT dalle geometrie.

Più dataset possono appartenere allo stesso SIN. I loro conteggi restano distinti nel foglio `Dataset` e la pipeline produce una cartella per SIN.

Un KML valido privo di Placemark produce zero aree. Le righe Excel sono conteggiate come prive di corrispondenza.

## 3. Come leggere i risultati

Nella cartella dell'esecuzione, aprire `Riepilogo_generale.xlsx`. `Riepilogo SIN` confronta i SIN. `Esiti ITER e caricamento` conta le esclusioni, le righe nei casi 1–5 e gli esiti del caricamento. `Dettaglio esiti` indica le coppie assenti dal CSV e i motivi di blocco. `Dataset` mantiene il dettaglio dei file e `Fonti` ne documenta la provenienza. `Comuni per area` riporta principale, candidati secondari e verifiche aperte. `Intersezioni comuni` riporta superficie e percentuale per ogni comune intersecato.

Poi entrare nella cartella del SIN e aprire `Riepilogo_SIN.xlsx`:

| Scheda | Unità di osservazione e uso |
| --- | --- |
| Sintesi | Un indicatore per riga, con numero, denominatore e percentuale |
| Esiti ITER e caricamento | Conteggi delle righe Excel per fase, caso e caricabilità |
| Dettaglio esiti | Primo blocco di ogni riga esclusa, aggregato per motivo e caso. Per le coppie assenti sono riportati entrambi i codici ITER |
| Aree KML | Un Placemark per riga, inclusi quelli senza corrispondenza Excel |
| Righe Excel | Una riga originale per riga, inclusi ID senza KML e dati ITER mancanti |
| Coppie ITER | Una coppia ordinata con lo stesso esito di mapping, conteggiata sulle righe collegate con almeno un ITER |
| Controlli MOSAICO | Un candidato con collegamento univoco e almeno un ITER, con geometria, Comune, campi mancanti ed errori |

`REPORT_SIN.txt` riporta anche il primo motivo di esclusione. Questi primi motivi sono mutuamente esclusivi: ogni riga Excel compare in un solo gruppo. I dettagli dei controlli possono invece mostrare più problemi sulla stessa riga, per esempio sia un Comune non risolto sia il tipo di soggetto mancante.

## 4. Avvio del codice e ordine delle funzioni

L'avvio semplice è `python esegui.py`. Lo script aggiunge `src` ai percorsi Python e chiama `main()` in `src/sin_kml_excel/cli.py`. `main()` legge gli argomenti e invoca `esegui()`.

`esegui()` esegue questi passaggi:

1. Legge impostazioni, elenco dataset, schema del template e riferimenti di mapping.
2. Raggruppa i dataset selezionati per SIN.
3. Verifica gli input selezionati, legge i Comuni e costruisce il loro indice spaziale. Crea la cartella di output dopo questi controlli.
4. Elabora ogni SIN con `analizza_sin()`.
5. Salva report, tabelle, vettori e template con `prepara_output()`.
6. Compone il riepilogo generale e verifica che non vi siano ID esportati ripetuti tra SIN.
7. Rilegge gli Excel e confronta gli ID con quelli degli shapefile.
8. Scrive `COMPLETATA` soltanto dopo il superamento dei controlli finali.

L'avanzamento mostra il SIN corrente, le quantità lette e gli esportabili. Usare i file di un'esecuzione il cui `STATO.txt` generale è `COMPLETATA`. Se si verifica un errore durante l'elaborazione, lo stato generale passa a `FALLITA`.

## 5. Lettura affidabile degli Excel

La funzione `leggi_excel()` è in `lettura.py`. Usa `XlsxArchive` della pipeline ricevuta per leggere le celle effettivamente presenti nell'archivio XML dell'Excel.

Alcuni estratti dichiarano come dimensione del foglio soltanto `A1` o `A1:A1`, anche quando contengono righe dati. Il lettore conta le celle presenti nel file.

Il lettore individua le intestazioni `id` e `Nome` ignorando maiuscole, minuscole e spazi in eccesso. La stessa normalizzazione si applica ai campi ITER e `Pub Priv`. Se un'intestazione usata dalla pipeline è duplicata, l'errore indica il file, il foglio e la riga. L'intestazione e le righe completamente vuote sono escluse. Un foglio con le sole intestazioni produce zero righe dati. Per ogni riga letta vengono conservati il file, il foglio, il numero di riga originale e una chiave di tracciabilità.

Gli ID sono confrontati come testo. `123` numerico e `123.0` diventano `"123"`; una stringa `"00123"` mantiene gli zeri iniziali. Un ID mancante non viene mai collegato a un altro ID mancante. I valori `Old Id` e `Id Sub` non sostituiscono automaticamente `id`.

## 6. Lettura dei KML e significato di area

`leggi_kml()` analizza ogni file una sola volta e recupera gli attributi `id` e `nomeArea` da `ExtendedData` e le geometrie da ciascun Placemark. L'unità contata è **un Placemark**, anche se contiene più poligoni in una MultiGeometry.

I KML sono letti in WGS84, EPSG:4326, secondo il loro formato. Il lettore originale gestisce anche file con sequenze di byte Windows-1252 o miste, mantenendo intatto il file di ingresso. Non usa un recupero XML permissivo che potrebbe perdere aree senza segnalarlo.

Un Placemark senza poligoni o con coordinate illeggibili resta nei conteggi e viene segnalato. La pipeline tenta di riparare le geometrie poligonali non valide e registra l'esito. Le geometrie riparate possono essere esportate se superano i controlli del template e del mapping.

## 7. Collegamento per ID e conteggi

`collega()` costruisce due dizionari di frequenze: quante righe Excel e quanti Placemark hanno ciascun ID, all'interno del SIN. In questo modo evita che un join molti-a-molti moltiplichi artificialmente i record.

Per ogni area aggiunge `N_RIGHE_EXCEL`; per ogni riga Excel aggiunge `N_AREE_KML`. Il collegamento esiste se il conteggio è maggiore di zero. Per l'esportazione, il collegamento deve essere univoco in entrambe le direzioni: un solo Placemark e una sola riga Excel per quell'ID.

I duplicati sono segnalati e bloccano l’esportazione automatica dei record coinvolti.

| Indicatore | Numeratore | Denominatore della percentuale |
| --- | --- | --- |
| Aree con/senza Excel | Placemark con almeno una / nessuna riga Excel per ID | Tutti i Placemark KML del SIN |
| Righe con/senza KML | Righe con almeno un / nessun Placemark per ID | Tutte le righe Excel del SIN |
| Righe con almeno un ITER | Righe con almeno un codice nelle quattro colonne delle matrici | Tutte le righe Excel del SIN |
| Aree collegate con ITER | Placemark il cui ID ha almeno una riga con un codice di matrice | Tutti i Placemark KML del SIN |
| Righe mappabili/non mappabili | Righe collegate con almeno un ITER, suddivise per esito | Righe collegate con almeno un ITER |
| Record esportati | Record che superano tutti i controlli | Tutti i Placemark KML del SIN |

Si controllano le identità `aree con Excel + aree senza Excel = aree KML`, `righe con KML + righe senza KML = righe Excel` e `mappabili + non mappabili = righe collegate con ITER`. Con denominatore zero la percentuale è non applicabile.

## 8. Normalizzazione dei codici ITER

`risolvi_alias()` risolve separatamente le due matrici:

| Matrice | Colonne lette | Campo interno |
| --- | --- | --- |
| Suolo/terra | `Iter Suolo`, `Iter Terra` | `ITER_SUOLO` |
| Acqua/falda | `Iter Acqua`, `Iter Falda` | `ITER_FALDA` |

Se è valorizzato un solo sinonimo, si usa quel valore. Se entrambi sono valorizzati e concordano, si usa il valore comune. Se differiscono, si registra un conflitto e si blocca l'assegnazione: non si applica una precedenza nascosta.

Si conservano sia i valori originali sia quelli normalizzati. `0` è un codice effettivamente presente e conta come non vuoto. Un campo vuoto non viene trasformato in `0`. La colonna `Iter`, priva di distinzione tra matrici, è conteggiata separatamente ma non viene copiata su entrambe le matrici.

## 9. Mapping verso i codici MOSAICO

`MappingReference.read()` legge `mase_single.csv` e `mase_pairs.csv`. Le eventuali coppie per analogia sono registrate nel CSV con `SOURCE_PAIR`. `map_mase_pair_to_mosaico()` cerca la coppia ordinata `(suolo, falda)`. Il report e i controlli di esportazione usano lo stesso esito di mapping per ogni riga. Le regole generali di sintesi restano diagnostiche.

Il progetto include i CSV usati dal codice e i metadati con la fonte. I prospetti documentano le corrispondenze e le proposte per le coppie assenti, con frequenze aggregate. Le proposte richiedono validazione prima di essere aggiunte al mapping. [Tabelle di riferimento](../src/mosaico_sin/reference/) · [Prospetti di mapping](mappatura_codici/)

I due codici principali sono SCP, stato corrente del procedimento, e SCC, stato corrente della contaminazione. Le descrizioni da scrivere nell'Excel vengono risolte dalle code list del template allegato.

| Caso | Significato nel riferimento | Comportamento configurato |
| --- | --- | --- |
| 1 | Corrispondenza determinata | Accettata se SCP e SCC sono disponibili |
| 2 | Corrispondenza generica documentata | Accettata secondo la politica già presente nella pipeline |
| 3 | Proposta fondata su un'assunzione da validare | Esclusa finché non è registrata una validazione esplicita della coppia |
| 4 | Incoerenza o necessità di ulteriori criteri/informazioni | Esclusa |
| 5 | Informazioni insufficienti per determinare lo stato | Esclusa |

Le coppie segnate nel riferimento come possibili errori restano escluse anche quando appartengono al caso 2, finché non viene registrata la revisione. La coppia realmente valorizzata `0,0` può usare la prima riga del riferimento, come nella pipeline originale; due celle vuote non la usano.

## 10. Geometrie, coordinate e Comuni

`analizza_sin()` controlla le geometrie e le intersezioni comunali per tutte le aree collegate univocamente. Per ogni SIN sceglie un CRS UTM metrico dalla posizione geografica e proietta le geometrie. Il CRS di output viene controllato contro le opzioni ammesse dal template.

Il centroide è calcolato nel CRS metrico, come nella pipeline originale. È un punto derivato dalla perimetrazione; può trovarsi fuori da un poligono concavo o da un insieme di parti disgiunte. La geometria esportata rimane il poligono KML, non il punto. Le coordinate nel template e il CRS nello shapefile sono coerenti.

`Comuni` legge lo shapefile nazionale una volta sola. Se manca `.shx`, lo ricostruisce soltanto in una copia temporanea. Per ciascun SIN usa l'indice spaziale per selezionare i Comuni candidati e proietta soltanto quel sottoinsieme.

### Come vengono assegnati i comuni

La pipeline interseca l'intero poligono con i confini comunali forniti. Per ogni comune calcola la superficie intersecata e la divide per la **superficie totale del sito**, compresa l'eventuale parte scoperta. Per l'assegnazione considera le intersezioni **superiori a 0,01 m²**. Le intersezioni più piccole e i contatti sul bordo restano visibili nel dettaglio.

Nel foglio `PROCEDIMENTO` del template MOSAICO, **F** contiene il codice del comune principale, **G** indica se il sito interessa più comuni e **H** e **I** ospitano il primo e il secondo comune secondario.

| Esito delle intersezioni sopra soglia | Comune principale (F) | Più comuni (G) | Comuni secondari (H e I) |
| --- | --- | --- | --- |
| Un solo comune | Assegnato anche con copertura parziale | `NO` | Campi vuoti |
| Più comuni, con uno che copre **oltre l'80%** del sito | Assegnato al comune sopra l'80% | `SI` | Gli altri compaiono come candidati da confermare |
| Più comuni, con il maggiore all'**80% o meno** | Da verificare | `SI` per intersezioni coerenti | Da verificare |

La soglia del comune principale è configurabile con `comune_principale_soglia_pct` in `configs/impostazioni.json`. Un sito senza intersezioni sopra soglia o con sovrapposizioni incoerenti fra confini richiede una verifica. I codici ISTAT sono trattati come testo a sei cifre e verificati nell'elenco `COMUNI` del template.

### Conferma dei secondari ed export

Quando **G = `SI`**, il template richiede almeno il primo comune secondario in **H**. Un sito può quindi avere il principale già assegnato e restare in attesa della conferma del secondario prima dell'export.

Per esempio, se il comune principale copre il 92% e un altro comune il 4%, il secondo compare tra i candidati da confermare.

Per registrare una conferma, indicare in `integrazioni_csv` il percorso di un CSV del SIN, relativo alla cartella del progetto. Il CSV usa il punto e virgola come separatore e contiene `ID_AREA`, `Codice primo Comune secondario`, l'eventuale `Codice secondo Comune secondario` ed `EVIDENZA`. Conservare i codici come testo a sei cifre e rilanciare la pipeline con `python esegui.py --sin "Nome SIN"`. Il CSV può contenere i soli secondari quando il principale è già stato assegnato.

### Dove controllare i risultati

- **Revisione comuni** nel riepilogo sintetico riporta le aree valutate e tre conteggi distinti per le verifiche aperte. Ogni area da rivedere compare una sola volta, nella colonna per il solo principale, i soli secondari oppure entrambi.
- **Comuni per area** in `Riepilogo_generale.xlsx` mostra il principale, la sua quota e i candidati secondari. La colonna **Esito revisione comuni** distingue le tre verifiche aperte e le aree con assegnazione comunale definita. Si può filtrare per SIN, ID ed esito.
- **Intersezioni comuni** nello stesso file mostra i metri quadrati e la percentuale di ciascun comune, filtrabili per SIN e ID.
- **`csv/Valori_candidati_template.csv`** nella cartella del singolo SIN mostra i valori proposti per le celle del template, comprese le aree ancora in attesa di verifica.

## 11. Compilazione del modello e controllo dell'esportabilità

`build_mosaico_procedimento_table()` è riutilizzata dalla pipeline originale. Riceve la geometria KML e gli attributi Excel già collegati; il nome interno `SHP_SOURCE_ROWS` è mantenuto per compatibilità, ma in questa versione indica l'indice delle righe Excel collegate. Non indica uno shapefile di ingresso.

Il modello viene letto per individuare intestazioni, prima riga dati, capacità, campi obbligatori, menu e regole di coerenza. Non si basa soltanto su una lista di colonne scritta a mano.

| Dato nel template | Fonte adottata |
| --- | --- |
| Codice del procedimento | ID comune a KML ed Excel |
| ARPA/APPA, autorità, data di attivazione, motivo e codice SIN | `Tabella_SIN_per_MOSAICO.xlsx`, come nella pipeline ricevuta |
| Comune principale e secondari | Intersezione della perimetrazione con i confini comunali |
| Indirizzo | `nomeArea` KML, con ripiego su `Nome` Excel se manca il nome KML; è la convenzione ereditata, non un indirizzo civico verificato |
| Coordinate e sistema di riferimento | Centroide metrico della geometria KML e CRS ammesso dal modello |
| Stato corrente del procedimento e contaminazione | Mapping della coppia ITER e code list del template |
| Tipo soggetto | `Pub Priv`: legenda 1 pubblico, 2 privato, riportata nei profili originali e riusata sul medesimo campo dei nuovi estratti |
| Tipo corrente del procedimento | Default ereditato `Non noto-DLgs 152/06` |
| Sito orfano | Default ereditato `NO` |
| Ruolo soggetto | Default ereditato `Non disponibile` |
| Tipo di perimetrazione | Default ereditato `AMM` |
| Data di aggiornamento del vettore | Nulla: non ricavata dal nome dell'archivio né dalla data di elaborazione |

Le assunzioni sono visibili nelle configurazioni e nella tracciabilità. Un `Pub Priv` mancante non è trasformato in privato. Dati generali SIN mancanti o descrizioni non accettate dalle code list possono bloccare l'esportazione. Le note generali della tabella SIN non sono una verifica amministrativa aggiornata; sono conservate in `fonti_e_impostazioni.json`.

Per essere selezionato il record deve superare tutti i controlli: collegamento univoco, geometria valida, mapping accettato, campi obbligatori completi, valori nei domini del template, coerenza tra stati, metadati territoriali e assunzioni bloccanti risolti. Il file `Valori_candidati_template.csv` consente di vedere cosa si sarebbe scritto per un candidato escluso; non è un secondo file pronto da caricare.

## 12. Scrittura e verifica dei file

`esporta_vettori()` seleziona soltanto i record esportabili e scrive `COD_REG`, `TIPO_PERIM`, `DATA_AGG` e geometria. Il campo `DATA_AGG` dello shapefile è una vera data DBF, anche quando tutti i valori sono nulli. La data non viene inventata per rendere il campo pieno.

Vengono scritti sia un GeoPackage sia uno shapefile completo. Un SIN senza record selezionati riceve un layer vuoto con schema e CRS dichiarati. Tutti i componenti dello shapefile devono essere mantenuti insieme.

`write_mosaico_template()` copia il template e cambia soltanto le celle dati di `PROCEDIMENTO`, eliminando eventuali valori dimostrativi nell'area di inserimento. Conserva formule, convalide, formattazione, protezioni, nomi definiti e gli altri fogli. Il modello consente 2.002 righe di inserimento; il codice interrompe l'esportazione se una futura selezione supera la capacità, invece di scrivere oltre le convalide.

I file sono riletti. Gli ID nel template, nello shapefile e nel GeoPackage devono coincidere anche nell'ordine. Si verificano geometrie valide, equivalenza geometrica dopo scrittura, CRS, tipo di perimetrazione, date e contenuto dei campi Excel. Si controlla inoltre che tutte le altre parti dell'archivio Excel originale siano rimaste inalterate.

Il riepilogo sintetico usa il relativo modello Excel. I file di caricamento usano il template MOSAICO e lo schema vettoriale previsto dalla pipeline.

## 13. Come aggiornare o estendere il progetto

Per aggiornare un SIN, sostituire i suoi input o modificare i percorsi e l'origine del KML in `configs/datasets.json`, poi rieseguire la pipeline.

Per aggiungere un SIN, inserire una nuova voce con `dataset`, `sin`, `excel`, `kml` e `provenienza_kml`. Il nome `sin` deve identificare esattamente una riga della tabella SIN. Più voci con lo stesso `sin` vengono riunite. Per nuovi formati con colonne diverse, adattare gli alias in `lettura.py` mantenendo i controlli sui conflitti.

Per una validazione documentata di una coppia del caso 3, compilare `policy.validated_mapping_pairs` in `configs/impostazioni.json`, ad esempio `"3|3": "Riferimento verificabile della validazione"`. Non inserire una falsa evidenza per aumentare gli esportabili. Il mapping delle coppie segnalate per revisione ha una configurazione distinta, `validated_reference_pairs`.

Per campi amministrativi verificati per singolo ID, usare un CSV di integrazione con `ID_AREA`, `EVIDENZA` e i nomi esatti dei campi del modello; impostare `integrazioni_csv` sul percorso del file. Il CSV deve essere limitato agli ID del SIN che si sta elaborando. Le integrazioni non possono sovrascrivere campi derivati protetti quali coordinate e stati del mapping. Per un sito multicomunale, integrare il principale e gli eventuali secondari in modo coerente con le intersezioni.

La configurazione di esempio usa `comune_principale_multicomune = dominant_overlap` e `comune_principale_soglia_pct = 80.0`. Le sovrapposizioni incoerenti fra confini richiedono una verifica.

## 14. Mappa dei file di codice

| File | Funzioni principali e responsabilità |
| --- | --- |
| `esegui.py` | Avvio del progetto senza installare un pacchetto locale |
| `src/sin_kml_excel/cli.py` | Selezione dei SIN, ciclo complessivo, riepilogo e finalizzazione |
| `src/sin_kml_excel/lettura.py` | Lettura dei record reali, normalizzazione ID/ITER e collegamento senza duplicare righe |
| `src/sin_kml_excel/analisi.py` | Conteggi, mapping, candidati e motivi finali per ogni record |
| `src/sin_kml_excel/territorio.py` | Caricamento dei Comuni e selezione spaziale per SIN |
| `src/sin_kml_excel/esportazione.py` | Tabelle di audit, CSV, report, vettori e verifica dell'Excel riletto |
| `src/mosaico_sin/mapping.py` | Motore di mapping recuperato dalla pipeline originale |
| `src/mosaico_sin/procedimento.py` | Compilazione dei valori del template e controllo dell'esportabilità |
| `src/mosaico_sin/xlsx_io.py` | Lettura OOXML, schema del template, scrittura conservativa e audit Excel |
| `src/mosaico_sin/municipalities.py` | Regole di attribuzione territoriale riutilizzate |
| `src/mosaico_sin/reference/` | Tabelle di mapping incluse nel progetto e usate dal codice |
| `tests/test_pipeline.py` | ID mancanti/duplicati, zeri iniziali, alias, dimensioni Excel errate, codifiche KML e regole di mapping |

Le vecchie fasi di coincidenza SHP/KML, mosaico geometrico e recupero tramite centroidi non sono eseguite. Le geometrie arrivano dai KML e il legame con gli attributi è esclusivamente per ID. Tutti gli output restano locali: il progetto non effettua caricamenti sul portale.
