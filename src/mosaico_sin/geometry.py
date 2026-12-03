from __future__ import annotations

import logging
import math
from typing import Any, Iterable

import geopandas as gpd
import pandas as pd
from pyproj import CRS
from shapely import force_2d, get_coordinates, make_valid, set_precision
from shapely.errors import GEOSException
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.validation import explain_validity

from .config import MatchingConfig
from .utils import dumps, text, unique_values

LOG = logging.getLogger(__name__)


def polygonal_parts(geom: BaseGeometry | None) -> BaseGeometry:
    if geom is None or geom.is_empty:
        return Polygon()
    if geom.geom_type in {"Polygon", "MultiPolygon"}:
        return geom
    parts = [polygonal_parts(x) for x in getattr(geom, "geoms", [])]
    return unary_union([x for x in parts if not x.is_empty]) if parts else Polygon()


def n_parts(geom: BaseGeometry | None) -> int:
    if geom is None or geom.is_empty:
        return 0
    if geom.geom_type == "Polygon":
        return 1
    return sum(n_parts(x) for x in getattr(geom, "geoms", []))


def validate_and_prepare_geometries(
    original: gpd.GeoDataFrame, side: str,
) -> tuple[gpd.GeoDataFrame, pd.DataFrame, pd.DataFrame]:
    """Ripara una copia di analisi; le righe rifiutate restano tracciate e nel denominatore logico."""
    prepared = original.copy(deep=True)
    repairs, rejected, geometries = [], [], []
    flags, errors, original_parts, repaired_parts, original_types = [], [], [], [], []
    for _, row in original.iterrows():
        geom = row.geometry
        before_type = geom.geom_type if geom is not None else "NULL"
        original_types.append(before_type)
        original_parts.append(n_parts(geom))
        repaired, error = False, text(row.get("_READ_ERROR"))
        if not error and (geom is None or geom.is_empty):
            error = "EMPTY_GEOMETRY"
        if not error and geom.geom_type not in {"Polygon", "MultiPolygon"}:
            error = f"NON_POLYGONAL_GEOMETRY:{geom.geom_type}"
        if not error:
            geom = force_2d(geom)
            if not geom.is_valid:
                reason = explain_validity(geom)
                raw = make_valid(geom)
                geom = polygonal_parts(raw)
                repaired = True
                repairs.append({"SIDE": side, "SOURCE_ROW": row['_SRC_ROW'],
                    "SOURCE_KEY": row['_SRC_KEY'], "ORIGINAL_TYPE": before_type,
                    "REPAIR_STAGE": "INPUT_PREPARATION", "REPAIR_CRS": str(original.crs),
                    "VALIDITY_REASON": reason, "MAKE_VALID_TYPE": raw.geom_type,
                    "ANALYSIS_TYPE": geom.geom_type, "NON_POLYGONAL_PARTS_REMOVED": raw.geom_type == 'GeometryCollection',
                    "ORIGINAL_WKB_HEX": row.geometry.wkb_hex,
                    "ANALYSIS_WKB_HEX": geom.wkb_hex})
            if geom.is_empty or not geom.is_valid or geom.area <= 0:
                error = "NO_VALID_POLYGONAL_SURFACE_AFTER_REPAIR"
        if error:
            rejected.append({"SIDE": side, "SOURCE_ROW": row['_SRC_ROW'],
                             "SOURCE_KEY": row['_SRC_KEY'], "REASON": error})
            geom = None
        geometries.append(geom)
        flags.append(repaired)
        errors.append(error)
        repaired_parts.append(n_parts(geom))
    prepared.geometry = gpd.GeoSeries(geometries, index=prepared.index, crs=original.crs)
    prepared["N_PARTS"] = original_parts
    prepared["N_PARTS_ANALYSIS"] = repaired_parts
    prepared["ORIGINAL_GEOMETRY_TYPE"] = original_types
    prepared["GEOMETRY_REPAIRED"] = flags
    prepared["_ANALYSIS_ERROR"] = errors
    LOG.info("%s: %d feature, %d riparazioni, %d rifiutate", side, len(original), len(repairs), len(rejected))
    return prepared, pd.DataFrame(repairs), pd.DataFrame(rejected)


def reproject_prepared_geometries(
    prepared: gpd.GeoDataFrame, crs: str | CRS, side: str,
) -> tuple[gpd.GeoDataFrame, pd.DataFrame, pd.DataFrame]:
    """Controlla anche la copia proiettata senza alterare inventario e flag originali."""
    projected = prepared.to_crs(crs)
    repairs, rejected = [], []
    for index, row in projected.iterrows():
        geom = row.geometry
        if geom is None:
            continue
        if not all(math.isfinite(v) for xy in get_coordinates(geom) for v in xy):
            raise ValueError(f'{side} {row["_SRC_KEY"]}: coordinate non finite dopo trasformazione CRS; '
                             'verificare CRS sorgente e dominio della proiezione')
        if not geom.is_valid:
            raw = make_valid(geom)
            fixed = polygonal_parts(raw)
            repairs.append({'SIDE': side, 'SOURCE_ROW': row['_SRC_ROW'],
                'SOURCE_KEY': row['_SRC_KEY'], 'ORIGINAL_TYPE': geom.geom_type,
                'REPAIR_STAGE': 'AFTER_REPROJECTION', 'REPAIR_CRS': str(projected.crs),
                'VALIDITY_REASON': explain_validity(geom), 'MAKE_VALID_TYPE': raw.geom_type,
                'ANALYSIS_TYPE': fixed.geom_type,
                'NON_POLYGONAL_PARTS_REMOVED': raw.geom_type == 'GeometryCollection',
                'ORIGINAL_WKB_HEX': geom.wkb_hex, 'ANALYSIS_WKB_HEX': fixed.wkb_hex,
                'AREA_BEFORE_REPAIR_M2': geom.area, 'AREA_AFTER_REPAIR_M2': fixed.area})
            projected.at[index, 'GEOMETRY_REPAIRED'] = True
            geom = fixed
        if geom.is_empty or not geom.is_valid or geom.area <= 0:
            reason = 'NO_VALID_POLYGONAL_SURFACE_AFTER_REPROJECTION'
            rejected.append({'SIDE': side, 'SOURCE_ROW': row['_SRC_ROW'],
                             'SOURCE_KEY': row['_SRC_KEY'], 'REASON': reason})
            projected.at[index, '_ANALYSIS_ERROR'] = reason
            geom = None
        projected.at[index, 'geometry'] = geom
        projected.at[index, 'N_PARTS_ANALYSIS'] = n_parts(geom)
    if repairs or rejected:
        LOG.warning('%s: dopo proiezione %d riparazioni e %d rifiuti tracciati',
                    side, len(repairs), len(rejected))
    return projected, pd.DataFrame(repairs), pd.DataFrame(rejected)


def validate_metric_crs(value: str | CRS) -> CRS:
    crs = CRS.from_user_input(value)
    if not crs.is_projected or len(crs.axis_info) < 2 or any(
        abs(a.unit_conversion_factor - 1.0) > 1e-8 for a in crs.axis_info[:2]
    ):
        raise ValueError(f"CRS analisi deve essere proiettato in metri: {crs}")
    return crs


def choose_analysis_crs(
    shp: gpd.GeoDataFrame, kml: gpd.GeoDataFrame, requested: str | None,
    max_extent_degrees: float = 6.0,
) -> CRS:
    if requested:
        return validate_metric_crs(requested)
    geoms = pd.concat([shp.to_crs(4326).geometry, kml.to_crs(4326).geometry], ignore_index=True)
    combined = gpd.GeoDataFrame(geometry=geoms, crs=4326)
    xmin, ymin, xmax, ymax = combined.total_bounds
    if not all(pd.notna([xmin, ymin, xmax, ymax])):
        raise ValueError("Nessuna geometria utilizzabile per stimare il CRS")
    if xmax - xmin > max_extent_degrees or ymax - ymin > max_extent_degrees or ymin < -80 or ymax > 84:
        raise ValueError("Estensione non adatta a un UTM automatico: specificare crs_analisi")
    crs = combined.estimate_utm_crs()
    if crs is None:
        raise ValueError("Impossibile stimare CRS metrico: specificare crs_analisi")
    LOG.info("CRS analisi stimato sull'estensione congiunta: %s", crs)
    return validate_metric_crs(crs)


def safe_union(geometries: Iterable[BaseGeometry], cfg: MatchingConfig) -> tuple[BaseGeometry, float]:
    geometries = list(geometries)
    if not geometries:
        return Polygon(), 0.0
    error = None
    for grid in cfg.precision_grids_m:
        try:
            parts = [set_precision(g, grid) if grid else g for g in geometries]
            if any(g.is_empty or g.area <= 0 for g in parts):
                raise ValueError(f"Unione: geometria annullata dalla griglia {grid} m")
            union = polygonal_parts(unary_union(parts))
            if union.is_empty or not union.is_valid:
                raise ValueError("Unione priva di superficie valida")
            return union, grid
        except GEOSException as exc:
            error = exc
    raise ValueError(f"Unione impossibile: {error}") from error


def dissolve_by_id(
    features: gpd.GeoDataFrame, id_field: str | None, name_field: str | None,
    side: str, cfg: MatchingConfig,
) -> tuple[gpd.GeoDataFrame, pd.DataFrame]:
    records, duplicates = [], []
    work = features.copy()
    work["_AREA_ID"] = work[id_field].map(text) if id_field else ""
    work["_GROUP_KEY"] = [f"{side}:ID:{v}" if v else f"{side}:ROW:{r}"
                           for v, r in zip(work['_AREA_ID'], work['_SRC_ROW'])]
    for key, group in work.groupby("_GROUP_KEY", sort=False):
        names = unique_values(group[name_field]) if name_field else []
        available = [g for g in group.geometry if g is not None and not g.is_empty]
        geom, grid = safe_union(available, cfg)
        rows = group['_SRC_ROW'].astype(int).tolist()
        record = {"AREA_KEY": key, "AREA_ID": group['_AREA_ID'].iloc[0],
            "SOURCE_ROWS": rows, "SOURCE_KEYS": group['_SRC_KEY'].tolist(),
            "SOURCE_FIDS": group['_SRC_FID'].tolist(), "N_FEATURES": len(group),
            "N_PARTS": int(group['N_PARTS'].sum()), "N_PARTS_ANALYSIS": n_parts(geom),
            "NAMES": names, "AREA_NAME": names[0] if len(names) == 1 else "",
            "NAME_CONFLICT_WITHIN_ID": len(names) > 1,
            "MISSING_ID": not bool(group['_AREA_ID'].iloc[0]),
            "HAS_REPAIRED_FEATURES": bool(group['GEOMETRY_REPAIRED'].any()),
            "INCOMPLETE_GROUP": len(available) != len(group),
            "DISSOLVE_GRID_M": grid, "geometry": geom if not geom.is_empty else None}
        records.append(record)
        if len(group) > 1 or record['MISSING_ID']:
            duplicates.append({"SIDE": side, **{k: dumps(v) if isinstance(v, list) else v
                for k, v in record.items() if k != 'geometry'}})
    return gpd.GeoDataFrame(records, geometry="geometry", crs=features.crs), pd.DataFrame(duplicates)


def summarize_input_geometry(features: gpd.GeoDataFrame, logical: gpd.GeoDataFrame, side: str) -> dict[str, Any]:
    return {"SIDE": side, "ORIGINAL_FEATURES": len(features),
        "ORIGINAL_MULTIPOLYGONS": int(features.ORIGINAL_GEOMETRY_TYPE.eq('MultiPolygon').sum()),
        "ORIGINAL_POLYGON_PARTS": int(features.N_PARTS.sum()),
        "ANALYSIS_POLYGON_PARTS": int(features.N_PARTS_ANALYSIS.sum()),
        "DISTINCT_NONEMPTY_IDS": logical.loc[~logical.MISSING_ID, 'AREA_ID'].nunique(),
        "MISSING_ID_FEATURES": int(logical.loc[logical.MISSING_ID, 'N_FEATURES'].sum()),
        "LOGICAL_AREAS": len(logical), "REJECTED_FEATURES": int(features['_ANALYSIS_ERROR'].ne('').sum()),
        "INCOMPLETE_LOGICAL_AREAS": int(logical.INCOMPLETE_GROUP.sum()),
        "REPAIRED_FEATURES": int(features.GEOMETRY_REPAIRED.sum())}


def calculate_pair_metrics(a: BaseGeometry, b: BaseGeometry, cfg: MatchingConfig) -> dict[str, Any]:
    """A=geometria SHP/unione; B=KML focale. Mancante=B\\A; eccedenza=A\\B."""
    error = None
    for grid in cfg.precision_grids_m:
        try:
            aa, bb = (set_precision(a, grid), set_precision(b, grid)) if grid else (a, b)
            if aa.is_empty or bb.is_empty or aa.area <= 0 or bb.area <= 0:
                raise ValueError(f"Confronto annullato da griglia {grid}")
            intersection = polygonal_parts(aa.intersection(bb))
            ai, a1, a2 = intersection.area, aa.area, bb.area
            union_area = a1 + a2 - ai
            return {"AREA_SHP_M2": a1, "AREA_KML_M2": a2,
                "AREA_INTERSECTION_M2": ai, "AREA_UNION_M2": union_area,
                "PCT_SHP": 100 * ai / a1, "PCT_KML": 100 * ai / a2,
                "IOU": min(1.0, ai / union_area), "PRECISION_GRID_M": grid,
                "AREA_MISSING_M2": max(0.0, a2 - ai), "AREA_EXCESS_M2": max(0.0, a1 - ai),
                "POSITIVE_ASSOCIATION": ai > cfg.area_min_m2}
        except GEOSException as exc:
            error = exc
    raise ValueError(f"Intersezione impossibile dopo tentativi tracciati: {error}") from error


PAIR_METRICS = ["AREA_SHP_M2", "AREA_KML_M2", "AREA_INTERSECTION_M2", "AREA_UNION_M2", "IOU",
                "PCT_SHP", "PCT_KML", "AREA_MISSING_M2", "AREA_EXCESS_M2", "PRECISION_GRID_M"]


def spatial_candidates(a: gpd.GeoDataFrame, b: gpd.GeoDataFrame, cfg: MatchingConfig,
                       level: str = "LOGICAL") -> pd.DataFrame:
    if a.crs != b.crs:
        raise ValueError("CRS diversi nel confronto")
    validate_metric_crs(a.crs)
    records = []
    index = b.sindex
    for i, row in a.iterrows():
        if row.geometry is None or row.geometry.is_empty:
            continue
        for pos in index.query(row.geometry, predicate="intersects"):
            other = b.iloc[int(pos)]
            metrics = calculate_pair_metrics(row.geometry, other.geometry, cfg)
            if not metrics['POSITIVE_ASSOCIATION']:
                continue
            records.append({"LEVEL": level, "SHP_KEY": row['AREA_KEY'], "KML_KEY": other['AREA_KEY'],
                            "SHP_ID": row['AREA_ID'], "KML_ID": other['AREA_ID'], **metrics})
    return pd.DataFrame(records, columns=["LEVEL", "SHP_KEY", "KML_KEY", "SHP_ID", "KML_ID",
                                         *PAIR_METRICS, "POSITIVE_ASSOCIATION"])


def internal_overlaps(gdf: gpd.GeoDataFrame, cfg: MatchingConfig, side: str) -> pd.DataFrame:
    records = []
    index = gdf.sindex
    for i, row in enumerate(gdf.itertuples()):
        if row.geometry is None or row.geometry.is_empty:
            continue
        for j in index.query(row.geometry, predicate="intersects"):
            if j <= i:
                continue
            other = gdf.iloc[int(j)]
            m = calculate_pair_metrics(row.geometry, other.geometry, cfg)
            if m['POSITIVE_ASSOCIATION']:
                records.append({"SIDE": side, "AREA_KEY_1": row.AREA_KEY,
                    "AREA_KEY_2": other['AREA_KEY'], **m})
    return pd.DataFrame(records, columns=["SIDE", "AREA_KEY_1", "AREA_KEY_2", *PAIR_METRICS,
                                         "POSITIVE_ASSOCIATION"])
