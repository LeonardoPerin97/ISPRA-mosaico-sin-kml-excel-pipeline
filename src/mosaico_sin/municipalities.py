"""Attribuzione territoriale sulla perimetrazione finale, con indice spaziale e audit."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
from zipfile import ZipFile

import geopandas as gpd
import pandas as pd
import pyogrio
from pyproj import CRS
from shapely.ops import unary_union

from .config import Config
from .geometry import (
    validate_and_prepare_geometries,
    reproject_prepared_geometries,
    validate_metric_crs,
)
from .utils import code, normalize_name, text
from .vector_io import check_configured_fields, read_vector

LOG = logging.getLogger(__name__)


@dataclass
class MunicipalityDataset:
    areas: gpd.GeoDataFrame
    repairs: pd.DataFrame
    rejected: pd.DataFrame
    metadata: dict[str, Any]


def _read_with_optional_index_copy(
    path: Path, config: Config, temporary: Path
) -> tuple[gpd.GeoDataFrame, bool]:
    cfg = config.comuni
    if path.suffix.lower() == ".zip":
        with ZipFile(path) as archive:
            # Non estrarre percorsi arbitrari forniti dall'archivio.
            members = [m for m in archive.infolist() if not m.is_dir()]
            shapes = [m for m in members if Path(m.filename).suffix.lower() == ".shp"]
            if len(shapes) != 1:
                raise ValueError(
                    "Archivio Comuni: deve contenere esattamente uno shapefile"
                )
            stem = Path(shapes[0].filename).stem
            for member in members:
                name = Path(member.filename)
                if name.stem == stem and name.suffix.lower() in {
                    ".shp",
                    ".shx",
                    ".dbf",
                    ".prj",
                    ".cpg",
                    ".sbn",
                    ".sbx",
                }:
                    target = temporary / name.name
                    if target.exists():
                        raise ValueError(
                            f"Componenti duplicate nell’archivio Comuni: {name.name}"
                        )
                    with archive.open(member) as source, target.open("wb") as out:
                        shutil.copyfileobj(source, out)
            path = temporary / Path(shapes[0].filename).name
    missing_index = (
        path.suffix.lower() == ".shp" and not path.with_suffix(".shx").is_file()
    )
    if missing_index:
        if not cfg.restore_missing_shx:
            raise FileNotFoundError(f"Indice .shx dei Comuni assente: {path}")
        if path.parent != temporary:
            for source in path.parent.glob(path.stem + ".*"):
                if source.is_file():
                    shutil.copy2(source, temporary / source.name)
            path = temporary / path.name
        previous = pyogrio.get_gdal_config_option("SHAPE_RESTORE_SHX")
        try:
            pyogrio.set_gdal_config_options({"SHAPE_RESTORE_SHX": "YES"})
            # Solo la copia temporanea riceve l'indice ricostruito dal driver.
            pyogrio.read_info(path)
        finally:
            pyogrio.set_gdal_config_options({"SHAPE_RESTORE_SHX": previous})
        if not path.with_suffix(".shx").is_file():
            raise ValueError(
                "Impossibile ricostruire .shx sulla copia temporanea dei Comuni"
            )
        LOG.warning("COMUNI: indice .shx ricostruito sulla sola copia temporanea")
    frame = read_vector(path, layer=cfg.layer, encoding=cfg.encoding, side="COMUNI")
    return frame, missing_index


def read_municipalities(
    config: Config, analysis_crs: CRS
) -> MunicipalityDataset | None:
    if not config.comuni.file:
        return None
    with tempfile.TemporaryDirectory(prefix="mosaico_comuni_") as name:
        original, restored = _read_with_optional_index_copy(
            config.comuni.file, config, Path(name)
        )
    check_configured_fields(
        original,
        {
            "codice Comune": config.comuni.campo_codice,
            "nome Comune": config.comuni.campo_nome,
        },
    )
    prepared, repairs, rejected = validate_and_prepare_geometries(original, "COMUNI")
    prepared, projected_repairs, projected_rejected = reproject_prepared_geometries(
        prepared, analysis_crs, "COMUNI"
    )
    repairs = pd.concat([repairs, projected_repairs], ignore_index=True)
    rejected = pd.concat([rejected, projected_rejected], ignore_index=True)
    if not rejected.empty:
        raise ValueError(
            f"Comuni: {len(rejected)} geometrie rifiutate; correggere la fonte prima dell’attribuzione territoriale"
        )
    prepared["_COM_CODE"] = prepared[config.comuni.campo_codice].map(code)
    prepared["_COM_CODE"] = prepared["_COM_CODE"].map(
        lambda v: v.zfill(6) if re.fullmatch(r"\d{1,6}", v) else ""
    )
    if prepared["_COM_CODE"].eq("").any():
        raise ValueError(
            "Comuni: codici ISTAT mancanti o non interpretabili come testo di 6 cifre"
        )
    prepared["_COM_NAME"] = prepared[config.comuni.campo_nome].map(text)
    areas = []
    for identifier, group in prepared.groupby("_COM_CODE", sort=False):
        names = list(dict.fromkeys(group["_COM_NAME"]))
        if len({normalize_name(n) for n in names}) != 1 or not names[0]:
            raise ValueError(
                f"Comuni: nomi mancanti o discordanti per codice {identifier}: {names}"
            )
        geometry = unary_union(group.geometry)
        if geometry.is_empty or not geometry.is_valid:
            raise ValueError(f"Comuni: unione non valida per {identifier}")
        areas.append(
            {
                "COM_CODE": identifier,
                "COM_NAME": names[0],
                "BOUNDARY_REPAIRED": bool(group.GEOMETRY_REPAIRED.any()),
                "SOURCE_ROWS": group["_SRC_ROW"].tolist(),
                "geometry": geometry,
            }
        )
    areas = gpd.GeoDataFrame(areas, geometry="geometry", crs=analysis_crs)
    priority = config.comuni.comune_prioritario or config.sin
    areas["PRIORITY_NAME"] = areas.COM_NAME.map(normalize_name).eq(
        normalize_name(priority)
    )
    areas.sindex  # Costruito una sola volta per tutte le aree del SIN.
    metadata = {
        "FILE": str(config.comuni.file),
        "ORIGINAL_CRS": str(original.crs),
        "ANALYSIS_CRS": str(analysis_crs),
        "ORIGINAL_FEATURES": len(original),
        "LOGICAL_MUNICIPALITIES": len(areas),
        "REPAIRS_N": len(repairs),
        "INDEX_RESTORED_IN_TEMP_COPY": restored,
        "PRIORITY_NAME": priority,
        "PRIORITY_NAME_FOUND": bool(areas.PRIORITY_NAME.any()),
        "CONTAINMENT_TOLERANCE_M2": config.comuni.containment_tolerance_m2,
        "MINIMUM_COVERAGE_PCT": config.comuni.minimum_coverage_pct,
        "DOMINANT_PRIMARY_PCT": config.comuni.dominant_primary_pct,
        "PRIMARY_FOR_MULTIPLE": config.comuni.primary_for_multiple,
        "READ_WARNINGS": original.attrs.get("READ_WARNINGS", []),
    }
    return MunicipalityDataset(areas, repairs, rejected, metadata)


def assign_municipalities(
    groups: gpd.GeoDataFrame, dataset: MunicipalityDataset | None, config: Config
) -> gpd.GeoDataFrame:
    """Il nome del SIN ordina la ricerca, non costituisce prova dell'appartenenza."""
    result = groups.copy()
    diagnostics = []
    cfg = config.comuni
    dominant_policy = cfg.primary_for_multiple == "dominant_overlap"
    for row in groups.to_dict("records"):
        d: dict[str, Any] = {
            "MUNICIPALITY_STATUS": "NOT_CONFIGURED",
            "MUNICIPALITY_MAIN_CODE": None,
            "MUNICIPALITY_MULTIPLE": None,
            "MUNICIPALITY_SECONDARY_CODES": [],
            "MUNICIPALITY_CANDIDATES": [],
            "MUNICIPALITY_INTERSECTIONS": [],
            "N_MUNICIPALITIES": 0,
            "MUNICIPALITY_REQUIRES_REVIEW": False,
            "MUNICIPALITY_PRIMARY_REQUIRES_REVIEW": False,
            "MUNICIPALITY_SECONDARIES_REQUIRE_REVIEW": False,
            "MUNICIPALITY_COVERED_PCT": None,
            "MUNICIPALITY_UNCOVERED_M2": None,
            "MUNICIPALITY_NAME_CHECKED_FIRST": None,
            "MUNICIPALITY_N_TESTED": 0,
            "MUNICIPALITY_BOUNDARY_REPAIRED": False,
        }
        geom = row.get("geometry")
        if dataset is None:
            diagnostics.append(d)
            continue
        if (
            not row.get("ID_AREA")
            or row.get("MATCH_STATUS") != "UNIQUE"
            or geom is None
            or geom.is_empty
            or not geom.is_valid
        ):
            d["MUNICIPALITY_STATUS"] = "NO_UNIQUE_FINAL_PERIMETER"
            diagnostics.append(d)
            continue
        areas = dataset.areas
        candidates = list(areas.sindex.query(geom, predicate="intersects"))
        # Verifica per prima l'area comunale omonima, mantenendo i candidati dell'indice.
        priority = areas.index[areas.PRIORITY_NAME].tolist()
        order = list(dict.fromkeys(priority + candidates))
        intersections, all_hits = [], []
        for index in order:
            municipality = areas.loc[index]
            d["MUNICIPALITY_N_TESTED"] += 1
            if municipality.PRIORITY_NAME:
                d["MUNICIPALITY_NAME_CHECKED_FIRST"] = municipality.COM_NAME
            intersection = geom.intersection(municipality.geometry)
            if intersection.is_empty:
                continue
            area = float(intersection.area)
            eligible = area > config.matching.area_min_m2
            if eligible:
                intersections.append(intersection)
            all_hits.append(
                {
                    "CODE": municipality.COM_CODE,
                    "NAME": municipality.COM_NAME,
                    "INTERSECTION_M2": area,
                    "PCT_PERIMETER": 100 * area / geom.area,
                    "COVERS_FULL_PERIMETER": bool(municipality.geometry.covers(geom)),
                    "BOUNDARY_REPAIRED": bool(municipality.BOUNDARY_REPAIRED),
                    "ABOVE_MIN_AREA": eligible,
                }
            )
        all_hits.sort(key=lambda x: (-x["INTERSECTION_M2"], x["CODE"]))
        hits = [hit for hit in all_hits if hit["ABOVE_MIN_AREA"]]
        d["MUNICIPALITY_INTERSECTIONS"] = all_hits
        d["MUNICIPALITY_CANDIDATES"], d["N_MUNICIPALITIES"] = hits, len(hits)
        d["MUNICIPALITY_BOUNDARY_REPAIRED"] = any(h["BOUNDARY_REPAIRED"] for h in hits)
        covered = float(unary_union(intersections).area) if intersections else 0.0
        missing = max(0.0, float(geom.area) - covered)
        coverage_pct = min(100.0, 100 * covered / geom.area)
        d["MUNICIPALITY_COVERED_PCT"] = coverage_pct
        d["MUNICIPALITY_UNCOVERED_M2"] = missing
        d["MUNICIPALITY_REQUIRES_REVIEW"] = True
        full_coverage = missing <= cfg.containment_tolerance_m2
        if not hits:
            if any(hit["INTERSECTION_M2"] > 0 for hit in all_hits):
                d["MUNICIPALITY_STATUS"] = "INTERSECTIONS_BELOW_MIN_AREA"
            elif all_hits:
                d["MUNICIPALITY_STATUS"] = "BOUNDARY_CONTACT_ONLY"
            else:
                d["MUNICIPALITY_STATUS"] = "OUTSIDE_MUNICIPAL_BOUNDARIES"
        elif (
            sum(h["INTERSECTION_M2"] for h in hits) - covered
            > cfg.containment_tolerance_m2
        ):
            d["MUNICIPALITY_STATUS"] = "OVERLAPPING_MUNICIPAL_BOUNDARIES"
        elif dominant_policy and len(hits) > 1 and hits[0]["PCT_PERIMETER"] > cfg.dominant_primary_pct:
            d.update(
                MUNICIPALITY_STATUS="MULTIPLE_DOMINANT_PRIMARY_SECONDARIES_TO_REVIEW",
                MUNICIPALITY_MAIN_CODE=hits[0]["CODE"],
                MUNICIPALITY_MULTIPLE="SI",
            )
        elif not (dominant_policy and len(hits) == 1) and not full_coverage and (
            cfg.minimum_coverage_pct == 100 or coverage_pct < cfg.minimum_coverage_pct
        ):
            d["MUNICIPALITY_STATUS"] = "PARTIALLY_COVERED_BY_MUNICIPAL_BOUNDARIES"
            if len(hits) > 1:
                d["MUNICIPALITY_MULTIPLE"] = "SI"
        elif len(hits) == 1:
            if full_coverage:
                status = "UNIQUE_FULL_COVERAGE"
            elif dominant_policy:
                status = "UNIQUE_PARTIAL_COVERAGE_ASSIGNED"
            else:
                status = "UNIQUE_COVERAGE_WITHIN_TOLERANCE"
            d.update(
                MUNICIPALITY_STATUS=status,
                MUNICIPALITY_MAIN_CODE=hits[0]["CODE"],
                MUNICIPALITY_MULTIPLE="NO",
                MUNICIPALITY_REQUIRES_REVIEW=False,
            )
        else:
            d.update(
                MUNICIPALITY_STATUS="MULTIPLE_MUNICIPALITIES_REQUIRES_PRIMARY_RULE",
                MUNICIPALITY_MULTIPLE="SI",
            )
            if cfg.primary_for_multiple == "largest_overlap":
                if (
                    abs(hits[0]["INTERSECTION_M2"] - hits[1]["INTERSECTION_M2"])
                    <= cfg.containment_tolerance_m2
                ):
                    d["MUNICIPALITY_STATUS"] = "MULTIPLE_MUNICIPALITIES_TIED_AREA"
                elif len(hits) > 3:
                    d["MUNICIPALITY_STATUS"] = "MORE_SECONDARIES_THAN_TEMPLATE_COLUMNS"
                else:
                    d.update(
                        MUNICIPALITY_STATUS="MULTIPLE_LARGEST_OVERLAP_EXPLICIT_POLICY",
                        MUNICIPALITY_MAIN_CODE=hits[0]["CODE"],
                        MUNICIPALITY_SECONDARY_CODES=[h["CODE"] for h in hits[1:]],
                        MUNICIPALITY_REQUIRES_REVIEW=False,
                    )
        if d["MUNICIPALITY_BOUNDARY_REPAIRED"]:
            d["MUNICIPALITY_REQUIRES_REVIEW"] = True
        review = d["MUNICIPALITY_REQUIRES_REVIEW"]
        d["MUNICIPALITY_PRIMARY_REQUIRES_REVIEW"] = review and (
            d["MUNICIPALITY_MAIN_CODE"] is None or d["MUNICIPALITY_BOUNDARY_REPAIRED"]
        )
        d["MUNICIPALITY_SECONDARIES_REQUIRE_REVIEW"] = review and len(hits) > 1
        diagnostics.append(d)
    for field in diagnostics[0] if diagnostics else []:
        result[field] = pd.Series(
            [d[field] for d in diagnostics], index=result.index, dtype=object
        )
    return result


def verifica_comuni_feature(
    features: gpd.GeoDataFrame,
    fonte: str,
    campo_id: str | None,
    campo_nome: str | None,
    comuni_feature: MunicipalityDataset,
    config: Config,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Restituisce riepilogo per feature, dettaglio per Comune e audit CRS."""

    for campo in [campo_id, campo_nome]:
        if campo and campo not in features.columns:
            raise ValueError(f"{fonte}: campo configurato assente: {campo}")

    validate_metric_crs(comuni_feature.areas.crs)

    # Lavora su una copia nel CRS metrico dei Comuni.
    # Gli input originali restano invariati.
    metriche, riparazioni, rifiuti = reproject_prepared_geometries(
        features,
        comuni_feature.areas.crs,
        fonte,
    )

    comuni_gdf = comuni_feature.areas
    indice = comuni_gdf.sindex

    risultati = []
    dettagli = []

    # Nessun filtro su ID o MATCH_STATUS:
    # viene esaminata ogni feature originale.
    for r in metriche.to_dict("records"):
        geom = r["geometry"]

        base = {
            "FONTE": fonte,
            "SOURCE_ROW": r["_SRC_ROW"],
            "SOURCE_KEY": r["_SRC_KEY"],
            "ID_ORIGINALE": (text(r.get(campo_id)) if campo_id else ""),
            "NOME_FEATURE": (text(r.get(campo_nome)) if campo_nome else ""),
            "N_PARTS": r["N_PARTS"],
            "CRS_ANALISI": str(metriche.crs),
            "GEOMETRY_REPAIRED": bool(r["GEOMETRY_REPAIRED"]),
            "AREA_FEATURE_M2": None,
            "N_COMUNI": 0,
            "CODICI_COMUNI": [],
            "COMUNI": [],
            "COPERTURE_PCT": [],
            "COMUNI_CONTENENTI": [],
            "PCT_COPERTA_TOTALE": None,
            "AREA_FUORI_COMUNI_M2": None,
            "AREA_SOVRAPP_CONFINI_M2": None,
            "ESITO": "NON_ANALIZZABILE",
            "MOTIVO": text(r.get("_ANALYSIS_ERROR")),
        }

        # Anche una feature non analizzabile rimane nella tabella.
        if (
            geom is None
            or geom.is_empty
            or geom.geom_type not in {"Polygon", "MultiPolygon"}
            or not geom.is_valid
            or geom.area <= 0
        ):
            base["MOTIVO"] = (
                base["MOTIVO"]
                or "Geometria assente, vuota, non poligonale o non valida"
            )
            risultati.append(base)
            continue

        area_feature = geom.area
        hits = []
        zone = []

        # L'indice spaziale seleziona i Comuni candidati.
        # Fra questi viene controllato prima quello prioritario del SIN.
        posizioni = sorted(
            indice.query(geom, predicate="intersects"),
            key=lambda p: (
                not bool(comuni_gdf.iloc[int(p)].PRIORITY_NAME),
                int(p),
            ),
        )

        for pos in posizioni:
            comune = comuni_gdf.iloc[int(pos)]

            try:
                zona = geom.intersection(comune.geometry)

                # Contenimento rigoroso dell'intera feature:
                # comprende anche eventuali contatti sul confine.
                contiene = bool(comune.geometry.covers(geom))

            except Exception as exc:
                raise RuntimeError(
                    f"Overlay {r['_SRC_KEY']} / Comune {comune.COM_CODE}: {exc}"
                ) from exc

            # Un contatto di bordo/punto non conta come appartenenza.
            # Sono escluse anche le superfici comuni sotto soglia.
            if zona.area <= config.matching.area_min_m2:
                continue

            zone.append(zona)

            hits.append(
                {
                    "COD_COMUNE": comune.COM_CODE,
                    "COMUNE": comune.COM_NAME,
                    "AREA_INTERSEZIONE_M2": zona.area,
                    "PCT_FEATURE": 100 * zona.area / area_feature,
                    "CONTIENE_INTERAMENTE": contiene,
                    "CONFINE_RIPARATO": bool(comune.BOUNDARY_REPAIRED),
                }
            )

        # Ordina i Comuni dalla maggiore alla minore superficie coperta.
        hits.sort(
            key=lambda h: (
                -h["AREA_INTERSEZIONE_M2"],
                h["COD_COMUNE"],
            )
        )

        # Usa l'unione delle intersezioni per evitare doppi conteggi
        # se i confini di due Comuni si sovrappongono.
        coperta = unary_union(zone).area if zone else 0.0

        fuori = max(
            0.0,
            area_feature - coperta,
        )

        sovrapposta = max(
            0.0,
            sum(h["AREA_INTERSEZIONE_M2"] for h in hits) - coperta,
        )

        if not hits:
            esito = "NESSUNA_INTERSEZIONE_SIGNIFICATIVA"

        elif sovrapposta > config.comuni.containment_tolerance_m2:
            esito = "CONFINI_COMUNALI_SOVRAPPOSTI"

        elif fuori > config.comuni.containment_tolerance_m2:
            esito = "COPERTURA_PARZIALE"

        elif len(hits) > 1:
            esito = "IN_PIU_COMUNI"

        elif hits[0]["CONTIENE_INTERAMENTE"]:
            esito = "INTERAMENTE_IN_UN_COMUNE"

        else:
            esito = "IN_UN_COMUNE_ENTRO_TOLLERANZA"

        base.update(
            AREA_FEATURE_M2=area_feature,
            N_COMUNI=len(hits),
            CODICI_COMUNI=[h["COD_COMUNE"] for h in hits],
            COMUNI=[h["COMUNE"] for h in hits],
            COPERTURE_PCT=[h["PCT_FEATURE"] for h in hits],
            COMUNI_CONTENENTI=[h["COMUNE"] for h in hits if h["CONTIENE_INTERAMENTE"]],
            PCT_COPERTA_TOTALE=min(
                100.0,
                100 * coperta / area_feature,
            ),
            AREA_FUORI_COMUNI_M2=fuori,
            AREA_SOVRAPP_CONFINI_M2=sovrapposta,
            ESITO=esito,
        )

        risultati.append(base)

        # Tabella lunga: una riga per coppia feature–Comune.
        for h in hits:
            dettagli.append(
                {
                    **{
                        k: base[k]
                        for k in [
                            "FONTE",
                            "SOURCE_ROW",
                            "SOURCE_KEY",
                            "ID_ORIGINALE",
                            "NOME_FEATURE",
                            "AREA_FEATURE_M2",
                            "CRS_ANALISI",
                        ]
                    },
                    **h,
                }
            )

    # Gli schemi sono definiti anche per risultati vuoti.
    colonne = [
        "FONTE",
        "SOURCE_ROW",
        "SOURCE_KEY",
        "ID_ORIGINALE",
        "NOME_FEATURE",
        "N_PARTS",
        "CRS_ANALISI",
        "GEOMETRY_REPAIRED",
        "AREA_FEATURE_M2",
        "N_COMUNI",
        "CODICI_COMUNI",
        "COMUNI",
        "COPERTURE_PCT",
        "COMUNI_CONTENENTI",
        "PCT_COPERTA_TOTALE",
        "AREA_FUORI_COMUNI_M2",
        "AREA_SOVRAPP_CONFINI_M2",
        "ESITO",
        "MOTIVO",
    ]

    colonne_dettaglio = [
        "FONTE",
        "SOURCE_ROW",
        "SOURCE_KEY",
        "ID_ORIGINALE",
        "NOME_FEATURE",
        "AREA_FEATURE_M2",
        "CRS_ANALISI",
        "COD_COMUNE",
        "COMUNE",
        "AREA_INTERSEZIONE_M2",
        "PCT_FEATURE",
        "CONTIENE_INTERAMENTE",
        "CONFINE_RIPARATO",
    ]

    LOG.info(
        "%s: verificate tutte le %d feature originali",
        fonte,
        len(features),
    )

    return (
        pd.DataFrame(risultati, columns=colonne),
        pd.DataFrame(dettagli, columns=colonne_dettaglio),
        pd.concat([riparazioni, rifiuti], ignore_index=True),
    )
