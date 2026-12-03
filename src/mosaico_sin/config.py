from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4


_PATH_FIELDS = (
    "vettore_principale",
    "kml_aree",
    "tabella_sin",
    "template",
    "output_dir",
    "record_overrides_csv",
    "mapping_directory",
)


def _check_booleans(instance, names: tuple[str, ...]) -> None:
    for name in names:
        if not isinstance(getattr(instance, name), bool):
            raise ValueError(f"{name} deve essere un booleano JSON (true o false)")


def _check_finite(instance, names: tuple[str, ...]) -> None:
    for name in names:
        value = getattr(instance, name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{name} deve essere un numero finito")


def _new_output(root: Path, name: str) -> Path:
    """Sceglie un nome senza creare directory; ogni avvio resta indipendente."""
    label = re.sub(r"[^\w-]+", "_", name, flags=re.UNICODE).strip("_") or "SIN"
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:6]
    return root / "runs" / f"{label}_{run_id}"


def _merge_config(base: dict[str, Any], local: dict[str, Any]) -> dict[str, Any]:
    """Sovrappone le sole differenze; {} e null cancellano un valore ereditato."""
    merged = deepcopy(base)
    for key, value in local.items():
        if isinstance(value, dict) and value and isinstance(merged.get(key), dict):
            merged[key] = _merge_config(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def _read_config(path: Path, parents: tuple[Path, ...] = ()) -> dict[str, Any]:
    """Risolve extends e i percorsi rispetto al file che li dichiara."""
    path = path.expanduser().resolve()
    if path in parents:
        chain = " -> ".join(str(p) for p in (*parents, path))
        raise ValueError(f"Eredità circolare nelle configurazioni: {chain}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Configurazione non trovata: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"JSON non valido in {path}: {exc.msg} (riga {exc.lineno})"
        ) from exc
    if not isinstance(data, dict):
        raise ValueError(f"La configurazione deve essere un oggetto JSON: {path}")
    parent = data.pop("extends", None)
    if parent is not None and (not isinstance(parent, str) or not parent.strip()):
        raise ValueError(f"extends deve indicare un solo file JSON: {path}")
    inherited = _read_config(path.parent / parent, (*parents, path)) if parent else {}
    # Un profilo può risiedere anche in examples/: ogni percorso conserva
    # l'origine del file che lo dichiara, non quella del profilo finale.
    for key in _PATH_FIELDS:
        if data.get(key) is not None:
            value = Path(data[key]).expanduser()
            data[key] = (
                value if value.is_absolute() else (path.parent / value).resolve()
            )
    if isinstance(data.get("comuni"), dict) and data["comuni"].get("file") is not None:
        value = Path(data["comuni"]["file"]).expanduser()
        data["comuni"]["file"] = (
            value if value.is_absolute() else (path.parent / value).resolve()
        )
    return _merge_config(inherited, data)


@dataclass(frozen=True)
class MatchingConfig:
    """Soglie metriche e limiti della ricerca; i profili contengono solo le scelte esplicite."""
    iou_coincidenza: float = 0.999
    area_min_m2: float = 0.01
    pct_componente_in_focale: float = 95.0
    pct_copertura_quasi_totale: float = 99.9
    overlap_interno_max_m2: float = 1.0
    overlap_interno_max_fraction: float = 0.0001
    max_mosaic_candidates: int = 12
    max_mosaic_subsets: int = 4096
    precision_grids_m: tuple[float, ...] = (0.0, 0.001, 0.01)
    fuzzy_similarity: float = 0.85
    centroid_auto_accept: bool = False
    centroid_min_iou: float = 0.0
    representative_point_diagnostic: bool = True
    best_overlap_metric: str = "AREA_INTERSECTION_M2"

    def __post_init__(self) -> None:
        _check_booleans(self, ("centroid_auto_accept", "representative_point_diagnostic"))
        _check_finite(self, (
            "iou_coincidenza", "area_min_m2", "pct_componente_in_focale",
            "pct_copertura_quasi_totale", "overlap_interno_max_m2",
            "overlap_interno_max_fraction", "fuzzy_similarity", "centroid_min_iou",
        ))
        if any(type(v) is not int for v in (self.max_mosaic_candidates, self.max_mosaic_subsets)):
            raise ValueError("I limiti della ricerca mosaici devono essere interi")
        if not 0 < self.iou_coincidenza <= 1 or self.area_min_m2 < 0:
            raise ValueError("IoU deve essere in (0,1]; area_min_m2 non negativa")
        if not 0 < self.pct_componente_in_focale <= 100:
            raise ValueError("pct_componente_in_focale deve essere in (0,100]")
        if not 0 < self.pct_copertura_quasi_totale <= 100:
            raise ValueError("pct_copertura_quasi_totale deve essere in (0,100]")
        if self.max_mosaic_candidates < 2 or self.max_mosaic_subsets < 1:
            raise ValueError("Limiti ricerca mosaici non validi")
        if not self.precision_grids_m or self.precision_grids_m[0] != 0 or any(
            isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x < 0
            for x in self.precision_grids_m
        ):
            raise ValueError(
                "La prima griglia deve essere 0; tutte devono essere non negative"
            )
        if not 0 <= self.fuzzy_similarity <= 1 or not 0 <= self.centroid_min_iou <= 1:
            raise ValueError("Soglie fuzzy/centroide non valide")
        if self.best_overlap_metric not in {
            "AREA_INTERSECTION_M2",
            "IOU",
            "PCT_SHP",
            "PCT_KML",
        }:
            raise ValueError("Metrica best-overlap non riconosciuta")
        if self.overlap_interno_max_m2 < 0 or self.overlap_interno_max_fraction < 0:
            raise ValueError(
                "Le tolleranze di sovrapposizione interna devono essere non negative"
            )


@dataclass(frozen=True)
class PolicyConfig:
    # Una evidenza deve essere una descrizione verificabile (atto, data, referente).
    validated_assumptions: dict[str, str] = field(default_factory=dict)
    validated_mapping_pairs: dict[str, str] = field(default_factory=dict)
    validated_reference_pairs: dict[str, str] = field(default_factory=dict)
    validated_geometry_ids: dict[str, str] = field(default_factory=dict)
    accept_generic_mapping: bool = True
    generic_mapping_requires_validation: bool = False
    allow_blank_pair_reference: bool = False
    accept_zero_pair_reference: bool = True
    block_repaired_output: bool = True
    block_precision_fallback_output: bool = True
    block_kml_name_conflict: bool = True
    coordinates_conventional_for_polygons: str = "NO"
    unsupported_output_crs: str = "fallback_auto_utm"
    tipo_perimetrazione: str = "AMM"
    integer_template_area: str = "omit_use_vector"
    export_generic: bool = True
    require_dataset_date_for_ready: bool = False
    # Le note della tabella SIN restano visibili; il loro blocco generale è solo opt-in.
    sin_defaults_require_validation: bool = False

    def __post_init__(self) -> None:
        _check_booleans(self, (
            "accept_generic_mapping", "generic_mapping_requires_validation",
            "allow_blank_pair_reference", "accept_zero_pair_reference",
            "block_repaired_output", "block_precision_fallback_output",
            "block_kml_name_conflict", "export_generic",
            "require_dataset_date_for_ready", "sin_defaults_require_validation",
        ))
        if self.coordinates_conventional_for_polygons != "NO":
            raise ValueError(
                "Per un poligono associato il centroide è reale: usare NO (PDF §2.3)"
            )
        if self.unsupported_output_crs not in {"error", "fallback_auto_utm"}:
            raise ValueError("unsupported_output_crs non valido")
        if self.integer_template_area not in {"omit_use_vector", "round_documented"}:
            raise ValueError("integer_template_area non valido")
        for mapping in (
            self.validated_assumptions,
            self.validated_mapping_pairs,
            self.validated_reference_pairs,
            self.validated_geometry_ids,
        ):
            if any(not isinstance(v, str) or not v.strip() for v in mapping.values()):
                raise ValueError(
                    "Ogni validazione deve avere una evidenza testuale non vuota"
                )


@dataclass(frozen=True)
class MunicipalityConfig:
    file: Path | None = None
    campo_codice: str = "istat_comu"
    campo_nome: str = "nome_comun"
    comune_prioritario: str | None = None
    layer: str | None = None
    encoding: str | None = None
    restore_missing_shx: bool = True
    containment_tolerance_m2: float = 0.01
    primary_for_multiple: str = "manual_review"
    minimum_coverage_pct: float = 100.0
    dominant_primary_pct: float = 80.0

    def __post_init__(self) -> None:
        _check_booleans(self, ("restore_missing_shx",))
        _check_finite(self, ("containment_tolerance_m2", "minimum_coverage_pct", "dominant_primary_pct"))
        if not 0 < self.minimum_coverage_pct <= 100:
            raise ValueError("La soglia di copertura comunale deve essere in (0, 100]")
        if (
            not math.isfinite(self.containment_tolerance_m2)
            or self.containment_tolerance_m2 < 0
        ):
            raise ValueError("Tolleranza contenimento comunale non valida")
        if not 50 <= self.dominant_primary_pct < 100:
            raise ValueError("La soglia del comune dominante deve essere in [50, 100)")
        if self.primary_for_multiple not in {"manual_review", "largest_overlap", "dominant_overlap"}:
            raise ValueError(
                "primary_for_multiple: usare manual_review, largest_overlap o dominant_overlap"
            )


@dataclass(frozen=True)
class DiagnosticsConfig:
    livelli: tuple[str, ...] = ("FEATURE", "LOGICAL")
    sovrapposizioni_interne: bool = True
    esporta_csv: bool = False
    esporta_shapefile: bool = False
    soglia_iou_parziale: float = 0.80

    def __post_init__(self) -> None:
        object.__setattr__(self, "livelli", tuple(self.livelli))
        if (
            not self.livelli
            or len(set(self.livelli)) != len(self.livelli)
            or set(self.livelli) - {"FEATURE", "LOGICAL"}
        ):
            raise ValueError(
                "diagnostica.livelli: scegliere livelli distinti fra FEATURE e LOGICAL"
            )
        for name in ("sovrapposizioni_interne", "esporta_csv", "esporta_shapefile"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"diagnostica.{name} deve essere un booleano")
        _check_finite(self, ("soglia_iou_parziale",))
        if not 0 < self.soglia_iou_parziale < 1:
            raise ValueError("diagnostica.soglia_iou_parziale deve essere in (0, 1)")


@dataclass(frozen=True)
class Config:
    sin: str
    vettore_principale: Path
    kml_aree: Path
    tabella_sin: Path
    template: Path
    data_aggiornamento: str | None
    output_dir: Path
    data_aggiornamento_confermata: bool = True
    nota_data_aggiornamento: str = ""
    campo_id_shp: str | None = None
    campo_nome_shp: str | None = None
    campo_iter_suolo: str | None = None
    campo_iter_falda: str | None = None
    campo_tipo_soggetto: str | None = None
    tipo_soggetto_mapping: dict[str, str] = field(default_factory=dict)
    tipo_soggetto_mapping_confermato: bool = False
    nota_tipo_soggetto_mapping: str = ""
    campo_tipo_perim: str | None = None
    campo_data_aggiornamento: str | None = None
    campo_id_kml: str = "id"
    campo_nome_kml: str = "nomeArea"
    layer_principale: str | None = None
    encoding_principale: str | None = None
    encoding_kml_fallback: str | None = "cp1252"
    crs_input_if_missing: str | None = None
    crs_analisi: str | None = None
    crs_output: str | None = None
    max_auto_utm_extent_degrees: float = 6.0
    sin_aliases: dict[str, str] = field(default_factory=dict)
    # Campi template aggiuntivi: nome esatto -> campo del vettore principale.
    extra_field_mapping: dict[str, str] = field(default_factory=dict)
    # Costanti esplicite e correzioni puntuali, mai ottenute per primo valore arbitrario.
    template_constants: dict[str, Any] = field(default_factory=dict)
    template_constants_notes: dict[str, str] = field(default_factory=dict)
    template_defaults: dict[str, Any] = field(default_factory=dict)
    template_defaults_notes: dict[str, str] = field(default_factory=dict)
    record_overrides_csv: Path | None = None
    mapping_directory: Path | None = None
    matching: MatchingConfig = field(default_factory=MatchingConfig)
    policy: PolicyConfig = field(default_factory=PolicyConfig)
    comuni: MunicipalityConfig = field(default_factory=MunicipalityConfig)
    diagnostica: DiagnosticsConfig = field(default_factory=DiagnosticsConfig)
    export_shapefile: bool = True
    csv_separator: str = ";"

    def __post_init__(self) -> None:
        if self.data_aggiornamento:
            date.fromisoformat(self.data_aggiornamento)
        _check_booleans(self, (
            "data_aggiornamento_confermata", "tipo_soggetto_mapping_confermato", "export_shapefile",
        ))
        _check_finite(self, ("max_auto_utm_extent_degrees",))
        if not self.sin.strip():
            raise ValueError("SIN non valorizzato")
        if self.max_auto_utm_extent_degrees <= 0:
            raise ValueError("Estensione UTM automatica non valida")
        if self.csv_separator not in {";", ",", "\t"}:
            raise ValueError("Separatore CSV non valido")
        if self.diagnostica.soglia_iou_parziale >= self.matching.iou_coincidenza:
            raise ValueError("La soglia IoU dei parziali deve essere inferiore a quella di coincidenza")
        if (
            self.tipo_soggetto_mapping_confermato
            and self.tipo_soggetto_mapping
            and not self.nota_tipo_soggetto_mapping.strip()
        ):
            raise ValueError(
                "Una legenda soggetto confermata richiede una nota di provenienza"
            )
        if set(self.template_constants_notes) - set(self.template_constants):
            raise ValueError("Note di costanti template prive della relativa costante")
        if set(self.template_defaults_notes) - set(self.template_defaults):
            raise ValueError("Note di default template prive del relativo default")

    @classmethod
    def from_json(cls, path: str | Path) -> Config:
        """Carica un profilo; se manca output_dir genera una nuova cartella in runs.

        I profili in configs/ scrivono nella radice del progetto; un JSON autonomo
        scrive accanto al proprio file. Un output_dir esplicito resta rispettato.
        """
        path = Path(path).expanduser().resolve()
        data = _read_config(path)
        if not data.get("output_dir"):
            root = path.parent.parent if path.parent.name == "configs" else path.parent
            data["output_dir"] = _new_output(root, path.stem.capitalize())
        try:
            return cls.from_dict(data, path.parent)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Configurazione non valida in {path}: {exc}") from exc

    @classmethod
    def for_project(
        cls, project_root: str | Path, sin: str, *, output_dir: str | Path | None = None
    ) -> Config:
        """Legge il profilo del SIN e assegna una nuova cartella per il notebook.

        Non crea directory e non modifica la configurazione dopo l'avvio.
        from_json rimane disponibile per JSON completi e per la CLI esistente.
        """
        root = Path(project_root).expanduser().resolve()
        name = sin.strip().lower()
        if not name or any(
            c not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for c in name
        ):
            raise ValueError(
                "SIN non valido: usare il nome del profilo, per esempio Venezia"
            )
        profile = root / "configs" / f"{name}.json"
        if not profile.is_file():
            available = ", ".join(
                p.stem
                for p in sorted((root / "configs").glob("*.json"))
                if p.stem not in {"base", "comune"}
            )
            raise FileNotFoundError(
                f"Profilo SIN non trovato: {profile}. Disponibili: {available}"
            )
        config = cls.from_json(profile)
        if output_dir is None:
            target = _new_output(root, profile.stem.capitalize())
        else:
            target = Path(output_dir).expanduser()
            if not target.is_absolute():
                target = root / target
        return replace(config, output_dir=target.resolve())

    @classmethod
    def from_dict(cls, data: dict[str, Any], base_dir: str | Path = ".") -> Config:
        d = dict(data)
        base_dir = Path(base_dir).resolve()
        for key in _PATH_FIELDS:
            if d.get(key) is not None:
                p = Path(d[key]).expanduser()
                d[key] = p if p.is_absolute() else (base_dir / p).resolve()
        if not isinstance(d.get("matching"), MatchingConfig):
            d["matching"] = MatchingConfig(**d.get("matching", {}))
        if not isinstance(d.get("policy"), PolicyConfig):
            d["policy"] = PolicyConfig(**d.get("policy", {}))
        if not isinstance(d.get("comuni"), MunicipalityConfig):
            municipalities = dict(d.get("comuni", {}))
            if municipalities.get("file"):
                p = Path(municipalities["file"]).expanduser()
                municipalities["file"] = (
                    p if p.is_absolute() else (base_dir / p).resolve()
                )
            d["comuni"] = MunicipalityConfig(**municipalities)
        if not isinstance(d.get("diagnostica"), DiagnosticsConfig):
            d["diagnostica"] = DiagnosticsConfig(**d.get("diagnostica", {}))
        return cls(**d)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
