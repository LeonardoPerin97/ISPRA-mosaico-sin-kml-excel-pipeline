"""Genera la tabella MASE-MOSAICO in PDF.

Installazione: python -m pip install reportlab
Esecuzione: python genera_tabella_mase_mosaico.py
Per scegliere il percorso, aggiungere il nome del PDF come argomento.
"""

import argparse
import os
from pathlib import Path
from xml.sax.saxutils import escape
import reportlab
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, Table, TableStyle

def registra_font():
    font_bundled = Path(reportlab.__file__).resolve().parent / "fonts"
    candidate = [
        (Path("/usr/share/fonts/truetype/dejavu"), "DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
        (Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts", "arial.ttf", "arialbd.ttf"),
        (font_bundled, "Vera.ttf", "VeraBd.ttf"),
    ]
    for directory, regolare, grassetto in candidate:
        if (directory / regolare).is_file() and (directory / grassetto).is_file():
            pdfmetrics.registerFont(TTFont("DV", str(directory / regolare)))
            pdfmetrics.registerFont(TTFont("DV-Bold", str(directory / grassetto)))
            pdfmetrics.registerFontFamily("DV", normal="DV", bold="DV-Bold")
            return
    raise RuntimeError("Nessun font disponibile per generare il PDF.")


ink = colors.HexColor("#182F43")
muted = colors.HexColor("#42586A")
teal = colors.HexColor("#006E69")
line = colors.HexColor("#CBD8E2")

scp = {
    40:"Fase iniziale, con piano di caratterizzazione ancora da approvare",
    50:"Piano di caratterizzazione approvato",
    60:"Caratterizzazione conclusa, analisi di rischio o progetto alle CSC in attesa di approvazione",
    70:"Analisi di rischio approvata",
    80:"Progetto di messa in sicurezza operativa approvato",
    90:"Progetto di bonifica approvato",
    100:"Progetto di messa in sicurezza permanente approvato",
    110:"Progetto di intervento misto approvato",
    120:"Voce generica per progetto approvato di messa in sicurezza operativa, bonifica o messa in sicurezza permanente",
    200:"Nessun intervento necessario dopo le indagini preliminari",
    210:"Nessun intervento necessario dopo la caratterizzazione",
    220:"Nessun intervento necessario dopo l’analisi di rischio, con monitoraggio in corso",
    230:"Nessun intervento necessario dopo l’analisi di rischio, senza monitoraggio in corso",
    240:"Messa in sicurezza operativa conclusa, con eventuale certificazione",
    250:"Bonifica conclusa con certificazione",
    260:"Messa in sicurezza permanente conclusa con certificazione",
    270:"Intervento misto concluso con certificazione",
    280:"Voce generica per interventi conclusi e certificati",
}
scc = {"ATTES":"In attesa di accertamenti analitici", "P_CON":"Potenzialmente contaminato", "CONT":"Contaminato", "N_CON":"Non contaminato"}
sc = {"INDAG":"Da indagare", "CMCSC":"C > CSC", "CmCSC":"C < CSC", "CMCSR":"C > CSR", "CmCSR":"C < CSR"}

rows = [
 ("0", "Area in elenco senza poligono associato", [40], ["ATTES"], ["INDAG"], "Univoca", ""),
 ("1, 2", "Area non indagata", [40], ["ATTES"], ["INDAG"], "Univoca", ""),
 ("3", "Piano di caratterizzazione approvato e ancora da eseguire", [50], ["ATTES","P_CON"], ["INDAG","CMCSC"], "SCC e SC non univoci", "Servono gli esiti degli accertamenti e la validazione del criterio."),
 ("4", "Area potenzialmente contaminata, con C > CSC", [40,50,60], ["P_CON"], ["CMCSC"], "SCP non univoco", "Serve conoscere la fase raggiunta e validare il criterio di assegnazione."),
 ("5", "Progetto di bonifica presentato e analisi di rischio approvata", [70], ["CONT"], ["CMCSR"], "Univoca", ""),
 ("6, 7", "Progetto di bonifica approvato", [80,90,100,110,120], ["CONT"], ["CMCSR","CMCSC"], "Univoca con codice generico 120", "Il tipo di intervento permette di affinare SCP. Per SC serve sapere quale soglia è superata."),
 ("200", "Procedimento antecedente al DM 471/1999", [], [], [], "Non mappabile dal solo codice", "Manca una voce specifica."),
 ("300", "Procedimento concluso", [200,210,220,230,240,250,260,270,280], ["N_CON"], ["CmCSC","CmCSR"], "SCP e SC non univoci", "Servono la modalità di conclusione e la soglia di riferimento."),
 ("301", "Procedimento concluso con valori della caratterizzazione inferiori alle CSC", [210], ["N_CON"], ["CmCSC"], "Univoca", ""),
 ("302", "Procedimento concluso con valori inferiori alle CSR dopo l’analisi di rischio", [220,230], ["N_CON"], ["CmCSR"], "Proposta 230 da validare", "L’informazione sul monitoraggio distingue 220 da 230."),
 ("303", "Procedimento concluso con valori delle indagini preliminari inferiori alle CSC", [200], ["N_CON"], ["CmCSC"], "Univoca", ""),
 ("304", "Valori inferiori alle CSC dopo la messa in sicurezza d’emergenza", [200], ["N_CON"], ["CmCSC"], "Univoca", ""),
 ("305", "Valori inferiori alle CSC o alle CSR dopo la messa in sicurezza operativa", [240], ["N_CON"], ["CmCSC","CmCSR"], "Univoco", "SCP e SCC univoci. Per SC serve sapere quale soglia è stata usata."),
 ("500", "Area con parametri inferiori alle CSR", [220,230,240,250,260,270,280], ["N_CON"], ["CmCSR"], "SCP non univoco", "Servono la modalità di conclusione e, a seconda del caso, il monitoraggio o il tipo di intervento."),
 ("600", "Procedimento oggetto di transazione", [], [], [], "Non mappabile dal solo codice", "Manca una voce specifica."),
 ("1000", "Avvenuta bonifica certificata dalla Provincia", [240,250,260,270,280], ["N_CON"], ["CmCSC","CmCSR"], "Univoca con codice generico 280", "Il tipo di intervento permette di affinare SCP. Per SC serve la soglia di riferimento."),
]

# Le descrizioni dei procedimenti con molte opzioni mantengono tutti i codici.
short_scp = {
    200:"Nessun intervento dopo indagini preliminari",
    210:"Nessun intervento dopo caratterizzazione",
    220:"Nessun intervento dopo analisi di rischio con monitoraggio",
    230:"Nessun intervento dopo analisi di rischio senza monitoraggio",
    240:"Messa in sicurezza operativa conclusa",
    250:"Bonifica conclusa e certificata",
    260:"Messa in sicurezza permanente conclusa e certificata",
    270:"Intervento misto concluso e certificato",
    280:"Voce generica per interventi conclusi e certificati",
}
short_projects = {
    80:"Progetto di messa in sicurezza operativa approvato",
    90:"Progetto di bonifica approvato",
    100:"Progetto di messa in sicurezza permanente approvato",
    110:"Progetto di intervento misto approvato",
    120:"Voce generica per progetto approvato",
}
articulations = {
    "5":"<b>51</b> suolo · <b>52</b> falda<br/><b>53</b> entrambe",
    "6, 7":"<b>61, 71</b> suolo · <b>62, 72</b> falda<br/><b>63, 73</b> entrambe",
}
body = ParagraphStyle("body", fontName="DV", fontSize=9, leading=11.4, textColor=ink)
heading = ParagraphStyle("heading", fontName="DV-Bold", fontSize=9, leading=12, textColor=colors.white)
sub = ParagraphStyle("sub", fontName="DV", fontSize=9.2, leading=12.2, textColor=muted)
# Il colore dipende dall'esito. La spiegazione usa il colore del testo della tabella.
status_colors = {
    "Univoca": "#00675F",
    "Univoco": "#00675F",
    "Univoca con codice generico 120": "#477632",
    "Univoca con codice generico 280": "#477632",
    "Proposta 230 da validare": "#906A00",
    "SCC e SC non univoci": "#A34712",
    "SCP e SC non univoci": "#A34712",
    "SCP non univoco": "#A34712",
    "Non mappabile dal solo codice": "#8A3A34",
}


def options(values, descriptions):
    if not values:
        return "-"
    return "<br/>".join(f"<b>{code}</b> · {escape(descriptions[code])}" for code in values)

def procedure_options(code, phases, labels):
    if code in {"300", "500", "1000"}:
        return " · ".join(f"<b>{phase}</b> {escape(labels[phase])}" for phase in phases)
    return options(phases, labels)

def table_group(group):
    widths = [151, 255, 111, 96, 165]
    labels = ["Codice e significato<br/>MASE", "SCP MOSAICO<br/>Stato del procedimento",
              "SCC MOSAICO<br/>Stato della contaminazione", "SC MOSAICO<br/>Stato della concentrazione",
              "Esito per<br/>singola matrice"]
    data = [[Paragraph(label, heading) for label in labels]]
    for code, meaning, phases, contamination, concentration, status, details in group:
        source = f"<b>{code}</b><br/>{escape(meaning)}"
        if code in articulations:
            source += "<br/>" + articulations[code]
        labels = short_scp if code in {"300","500","1000"} else short_projects if code == "6, 7" else scp
        tint = status_colors.get(status, "#182F43")
        outcome = f'<font color="{tint}"><b>{escape(status)}</b></font>'
        if details:
            detail_text = escape(details)
            if code == "305":
                detail_text = detail_text.replace(". Per SC", ".<br/>Per SC")
            outcome += f"<br/>{detail_text}"
        data.append([Paragraph(t, body) for t in (source, procedure_options(code, phases, labels),
                    options(contamination, scc), options(concentration, sc), outcome)])
    table = Table(data, colWidths=widths, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,0), ink),
        ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#F0F5F8")]),
        ("LINEBELOW", (0,0), (-1,0), 1.4, teal),
        ("LINEBELOW", (0,1), (-1,-1), .35, line),
        ("VALIGN", (0,0), (-1,-1), "TOP"),
        ("LEFTPADDING", (0,0), (-1,-1), 8),
        ("RIGHTPADDING", (0,0), (-1,-1), 8),
        ("TOPPADDING", (0,0), (-1,-1), 5),
        ("BOTTOMPADDING", (0,0), (-1,-1), 5),
    ]))
    return table

def genera_pdf(destination):
    registra_font()
    destination.parent.mkdir(parents=True, exist_ok=True)
    width, height = landscape(A4)
    left, top, table_width = (width - 778)/2, height - 97, 778
    max_height = top - 60
    # Minimizza le pagine, mantenendo ogni riga intera e l'ordine dei codici.
    possible = []
    for split1 in range(1, len(rows)):
        for split2 in range(split1, len(rows)+1):
            groups = [rows[:split1], rows[split1:split2], rows[split2:]]
            groups = [group for group in groups if group]
            sizes = [table_group(group).wrap(table_width, max_height)[1] for group in groups]
            if max(sizes) <= max_height:
                possible.append((len(groups), max(sizes)-min(sizes), groups))
    assert possible, "Impaginazione non valida"
    _, _, groups = min(possible, key=lambda value: value[:2])
    doc = canvas.Canvas(str(destination), pagesize=(width, height))
    doc.setTitle("Corrispondenze MASE-MOSAICO per singola matrice")
    doc.setSubject("Codici MASE, significati MOSAICO ed esito della mappatura per singola matrice")
    for i, group in enumerate(groups, 1):
        doc.setFillColor(teal)
        doc.rect(left, height-33, 32, 3, fill=True, stroke=False)
        doc.setFillColor(ink)
        doc.setFont("DV-Bold", 22)
        doc.drawString(left, height-61, "Corrispondenze MASE-MOSAICO")
        subtitle = Paragraph("Mappatura per singola matrice (suolo o falda). SCP e SCC sono campi obbligatori. SC è facoltativo.", sub)
        _, h = subtitle.wrap(table_width, 30)
        subtitle.drawOn(doc, left, height-73-h)
        table = table_group(group)
        _, h = table.wrap(table_width, max_height)
        table.drawOn(doc, left, top-h)
        doc.setFont("DV-Bold", 8.2)
        doc.setFillColor(muted)
        doc.drawRightString(width-left, 20, f"{i} / {len(groups)}")
        doc.showPage()
    doc.save()
    print(f"{destination}: {len(groups)} pagine, gruppi {[len(g) for g in groups]}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Genera la tabella delle corrispondenze MASE-MOSAICO.")
    parser.add_argument("output", nargs="?", type=Path,
                        default=Path("Tabella_corrispondenze_MASE_MOSAICO.pdf"))
    genera_pdf(parser.parse_args().output)
