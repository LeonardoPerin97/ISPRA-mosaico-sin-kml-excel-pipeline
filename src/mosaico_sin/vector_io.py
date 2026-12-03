from __future__ import annotations

import logging
import warnings
import re
from pathlib import Path
from typing import Any

import geopandas as gpd
import pandas as pd
import pyogrio
from lxml import etree as ET
from shapely.geometry import MultiPolygon, Polygon

from .utils import text

LOG = logging.getLogger(__name__)


def _parse_xml(path: Path, fallback_encoding: str | None) -> tuple[Any, bool]:
    raw = path.read_bytes()
    parser = ET.XMLParser(resolve_entities=False, no_network=True, recover=False)
    try:
        return ET.fromstring(raw, parser), False
    except ET.XMLSyntaxError as original:
        if not fallback_encoding:
            raise ValueError(f"KML XML/codifica non validi: {path}: {original}") from original
        decoded = raw.decode("utf-8-sig", errors="surrogateescape")
        if not re.search(r"[\udc80-\udcff]", decoded):
            raise ValueError(f"KML XML non valido (nessun problema di codifica): {original}") from original
        decoded = re.sub(r"[\udc80-\udcff]+", lambda m: m.group().encode(
            "utf-8", errors="surrogateescape").decode(fallback_encoding), decoded)
        decoded = re.sub(r"^\s*<\?xml[^?]*\?>", "", decoded, count=1)
        try:
            root = ET.fromstring(decoded.encode("utf-8"), parser)
        except ET.XMLSyntaxError as exc:
            raise ValueError(f"KML ancora non valido dopo recupero {fallback_encoding}: {exc}") from exc
        LOG.warning("KML: recuperati byte %s senza alterare il file %s", fallback_encoding, path)
        return root, True


def _ring(node: Any) -> list[tuple[float, float]]:
    if node is None or not node.text:
        raise ValueError("Anello KML senza coordinate")
    coords = []
    for item in node.text.split():
        items = item.split(",")
        if len(items) < 2:
            raise ValueError(f"Coordinata KML non valida: {item}")
        coords.append((float(items[0]), float(items[1])))
    if len(coords) < 3:
        raise ValueError("Anello KML con meno di 3 vertici")
    if coords[0] != coords[-1]:
        coords.append(coords[0])
    return coords


def read_kml_preserving_extended_data(
    path: str | Path, *, id_field: str = "id", name_field: str = "nomeArea",
    fallback_encoding: str | None = "cp1252", side: str = "KML",
    require_identity_fields: bool = True, allow_empty: bool = False,
) -> gpd.GeoDataFrame:
    """Un record per Placemark, anche quando contiene più Polygon. Non usa <name> al posto di nomeArea."""
    path = Path(path)
    root, recovered = _parse_xml(path, fallback_encoding)
    records = []
    found_fields: set[str] = set()
    for ordinal, pm in enumerate(root.findall(".//{*}Placemark"), 1):
        attrs: dict[str, Any] = {}
        for node in pm.findall("./{*}ExtendedData/{*}Data"):
            value = node.find("./{*}value")
            if node.get("name"):
                key, val = node.get("name"), value.text if value is not None else None
                if key in attrs and attrs[key] != val:
                    raise ValueError(f"Placemark {ordinal}: ExtendedData duplicato e discordante: {key}")
                attrs[key] = val
        for node in pm.findall("./{*}ExtendedData/{*}SchemaData/{*}SimpleData"):
            if node.get("name"):
                key, val = node.get("name"), node.text
                if key in attrs and attrs[key] != val:
                    raise ValueError(f"Placemark {ordinal}: SimpleData duplicato e discordante: {key}")
                attrs[key] = val
        found_fields.update(attrs)
        if any(key.startswith('_SRC_') for key in attrs):
            raise ValueError(f'Placemark {ordinal}: ExtendedData usa chiavi riservate _SRC_')
        polygons = []
        error = ""
        try:
            for node in pm.findall(".//{*}Polygon"):
                shell = node.find("./{*}outerBoundaryIs/{*}LinearRing/{*}coordinates")
                holes = [_ring(x) for x in node.findall("./{*}innerBoundaryIs/{*}LinearRing/{*}coordinates")]
                polygons.append(Polygon(_ring(shell), holes))
            if not polygons:
                error = "NON_POLYGONAL_PLACEMARK"
        except (ValueError, TypeError) as exc:
            error = f"KML_GEOMETRY_PARSE_ERROR: {exc}"
        geom = (polygons[0] if len(polygons) == 1 else MultiPolygon(polygons)) if polygons and not error else None
        missing = [f for f in (id_field, name_field) if f not in attrs]
        records.append({**attrs, "_SRC_ROW": ordinal, "_SRC_FID": pm.get("id", ""),
                        "_SRC_KEY": f"{side}:{ordinal}", "_PLACEMARK": ordinal,
                        "_READ_ERROR": error, "_MISSING_EXTENDED_FIELDS": "|".join(missing),
                        "_ENCODING_RECOVERED": recovered, "geometry": geom})
    if not records:
        if allow_empty:
            return gpd.GeoDataFrame(
                columns=['_SRC_ROW', '_SRC_FID', '_SRC_KEY', '_PLACEMARK', '_READ_ERROR',
                         '_MISSING_EXTENDED_FIELDS', '_ENCODING_RECOVERED', 'geometry'],
                geometry='geometry', crs='EPSG:4326',
            )
        raise ValueError(f"KML privo di Placemark: {path}")
    missing = [f for f in (id_field, name_field) if f not in found_fields]
    if missing and require_identity_fields:
        raise ValueError(f"KML: ExtendedData mancanti {missing}; campi disponibili: {sorted(found_fields)}")
    LOG.info("%s: letti %d Placemark; errori o non poligonali: %d", side, len(records),
             sum(bool(r['_READ_ERROR']) for r in records))
    return gpd.GeoDataFrame(records, geometry="geometry", crs="EPSG:4326")


def read_vector(
    path: str | Path, *, layer: str | None = None, encoding: str | None = None,
    crs_if_missing: str | None = None, side: str = "SHP", kml_id_field: str = "id",
    kml_name_field: str = "nomeArea", kml_fallback_encoding: str | None = "cp1252",
) -> gpd.GeoDataFrame:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Input vettoriale assente: {path}")
    if path.suffix.lower() == ".kml":
        gdf = read_kml_preserving_extended_data(path, id_field=kml_id_field,
            name_field=kml_name_field, fallback_encoding=kml_fallback_encoding, side=side,
            require_identity_fields=side == 'KML')
    else:
        if path.suffix.lower() == ".shp":
            available = {p.suffix.lower() for p in path.parent.glob(path.stem + ".*")}
            for suffix in (".shp", ".shx", ".dbf"):
                if suffix not in available:
                    raise FileNotFoundError(f"Shapefile incompleto: manca {path.stem}{suffix}")
        if path.suffix.lower() == ".gpkg" and layer is None:
            layers = pyogrio.list_layers(path)
            if len(layers) != 1:
                raise ValueError(f"GeoPackage con {len(layers)} layer: specificare layer_principale; {layers.tolist()}")
        kwargs: dict[str, Any] = {"fid_as_index": True}
        if encoding:
            kwargs["encoding"] = encoding
        if layer:
            kwargs["layer"] = layer
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter('always', RuntimeWarning)
            gdf = gpd.read_file(path, engine="pyogrio", **kwargs)
        read_warnings = [{'CATEGORY': w.category.__name__, 'MESSAGE': str(w.message)} for w in captured]
        for warning in read_warnings:
            LOG.warning('Driver lettura %s: %s', path.name, warning['MESSAGE'])
        reserved = [c for c in gdf if c.startswith("_SRC_") or c in {"_READ_ERROR", "_ANALYSIS_ERROR"}]
        if reserved:
            raise ValueError(f"Campi input riservati alla pipeline: {reserved}")
        gdf["_SRC_FID"] = [str(x) for x in gdf.index]
        gdf = gdf.reset_index(drop=True)
        gdf["_SRC_ROW"] = range(1, len(gdf) + 1)
        gdf["_SRC_KEY"] = [f"{side}:{i}" for i in gdf["_SRC_ROW"]]
        gdf["_READ_ERROR"] = ""
        gdf.attrs['READ_WARNINGS'] = read_warnings
    if gdf.empty:
        raise ValueError(f"Input vuoto: {path}")
    if gdf.crs is None:
        if not crs_if_missing:
            raise ValueError(f"CRS mancante in {path}; fornire crs_input_if_missing da metadati verificati")
        LOG.warning("CRS input assente: assegnazione esplicita %s", crs_if_missing)
        gdf = gdf.set_crs(crs_if_missing)
        gdf["_CRS_ASSIGNED"] = True
    else:
        gdf["_CRS_ASSIGNED"] = False
    return gdf


def check_configured_fields(gdf: pd.DataFrame, fields: dict[str, str | None]) -> list[str]:
    missing = [f"{purpose}={field}" for purpose, field in fields.items() if field and field not in gdf]
    if missing:
        raise ValueError(f"Campi configurati assenti: {missing}. Disponibili: {list(gdf.columns)}")
    unconfigured = [purpose for purpose, field in fields.items() if field is None]
    if unconfigured:
        LOG.warning("Campi non configurati (nessun valore sarà inventato): %s", unconfigured)
    return unconfigured
