"""Avvio dalla cartella di progetto: python esegui.py [--sin Brindisi]."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / 'src'))
from sin_kml_excel.cli import main
if __name__ == '__main__':
    main()
