"""Comuni letti una volta; ogni SIN usa soltanto i candidati del suo indice spaziale."""
from pathlib import Path
import tempfile
import geopandas as gpd
import pandas as pd
import pyogrio
from shapely import make_valid
from mosaico_sin.geometry import polygonal_parts
from mosaico_sin.municipalities import MunicipalityDataset, _read_with_optional_index_copy, assign_municipalities
from mosaico_sin.utils import code, normalize_name


class Comuni:
    def __init__(self, config):
        with tempfile.TemporaryDirectory(prefix='sin_comuni_') as temp:
            frame, restored = _read_with_optional_index_copy(config.comuni.file, config, Path(temp))
        self.frame = frame
        self.frame['COM_CODE'] = frame[config.comuni.campo_codice].map(lambda v: code(v).zfill(6))
        self.frame['COM_NAME'] = frame[config.comuni.campo_nome]
        self.frame.sindex
        self.restored = restored

    def assegna(self, groups, config):
        if groups.geometry.isna().all():
            return assign_municipalities(groups, MunicipalityDataset(self.frame.iloc[:0],
                pd.DataFrame(), pd.DataFrame(), {}), config)
        bounds = groups.to_crs(self.frame.crs).total_bounds
        # Query sull'indice: non si proietta tutta Italia ad ogni SIN.
        from shapely.geometry import box
        idx = self.frame.sindex.query(box(*bounds), predicate='intersects')
        candidates = self.frame.iloc[idx].copy().to_crs(groups.crs)
        candidates['BOUNDARY_REPAIRED'] = ~candidates.geometry.is_valid
        candidates['geometry'] = [polygonal_parts(make_valid(g)) if not g.is_valid else g for g in candidates.geometry]
        candidates['PRIORITY_NAME'] = candidates.COM_NAME.map(normalize_name).eq(normalize_name(config.sin))
        candidates['SOURCE_ROWS'] = [[int(i)] for i in candidates.index]
        candidates = candidates.reset_index(drop=True)
        data = MunicipalityDataset(candidates, pd.DataFrame(), pd.DataFrame(), {'INDEX_RESTORED': self.restored})
        return assign_municipalities(groups, data, config)
