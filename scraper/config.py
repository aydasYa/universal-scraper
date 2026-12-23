from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

LOGGER = logging.getLogger(__name__)
SIMPLE_KEYS = (
    "PROJEKT_NAME",
    "SUCHBEGRIFFE",
    "DE_WEIT",
    "ORTE",
    "TESTLAUF",
    "GOOGLE_KATEGORIE",
    "PASST",
    "UNSICHER",
    "PASST_NICHT",
    "MAX_GOOGLE_ANFRAGEN",
    "EMAILS_SUCHEN",
)
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


@dataclass(frozen=True)
class BranchConfig:
    slug: str
    name: str
    search_terms: list[str]
    category: str = ""
    google_included_type: str = ""
    positive_terms: list[str] = field(default_factory=list)
    uncertain_terms: list[str] = field(default_factory=list)
    negative_terms: list[str] = field(default_factory=list)
    areas: list[str] = field(default_factory=list)  # leer = ganz Deutschland
    max_requests: int | None = None  # None = Standard des Befehls, 0 = kein Limit
    find_emails: bool = True
    test_data: bool = False

    @property
    def data_dir(self) -> Path:
        base = Path("data") / "projects" / self.slug
        return base / "test" if self.test_data else base

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw" / "google_places"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "processed"

    @property
    def final_dir(self) -> Path:
        return self.data_dir / "final"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def google_checkpoint_path(self) -> Path:
        return self.data_dir / "checkpoints" / "google_places.jsonl"

    @property
    def areas_path(self) -> Path:
        return self.data_dir / "checkpoints" / "orte.json"

    @property
    def contact_checkpoint_path(self) -> Path:
        return self.data_dir / "checkpoints" / "contact_enrichment.jsonl"

    @property
    def keyword_columns(self) -> dict[str, str]:
        return {term: "kw_" + term.lower().replace(" ", "_").replace("-", "_") for term in self.search_terms}

    @property
    def effective_positive_terms(self) -> list[str]:
        if self.positive_terms:
            return self.positive_terms
        terms = list(self.search_terms)
        if self.google_included_type:
            terms.append(self.google_included_type)
        return terms


def _list(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()]


def _validate_slug(slug: str) -> None:
    if not SLUG_RE.match(slug):
        raise ValueError("Config project.slug may only contain lowercase letters, numbers, '_' and '-'.")


def _load_modern_config(data: dict[str, Any]) -> BranchConfig:
    project = data.get("project") or {}
    search = data.get("search") or {}
    google = data.get("google") or {}
    relevance = data.get("relevance") or {}
    terms = _list(search.get("terms"))
    if not terms:
        raise ValueError("Config must define at least one search term in search.terms.")
    slug = str(project.get("slug") or "").strip()
    name = str(project.get("name") or "").strip()
    if not slug:
        raise ValueError("Config must define project.slug.")
    _validate_slug(slug)
    if not name:
        raise ValueError("Config must define project.name.")
    return BranchConfig(
        slug=slug,
        name=name,
        category=str(project.get("category") or "").strip(),
        search_terms=terms,
        google_included_type=str(google.get("included_type") or "").strip(),
        positive_terms=_list(relevance.get("positive_terms")),
        uncertain_terms=_list(relevance.get("uncertain_terms")),
        negative_terms=_list(relevance.get("negative_terms")),
    )


def _slug_from_name(name: str) -> str:
    text = name.lower()
    for umlaut, plain in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        text = text.replace(umlaut, plain)
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


def _switch(data: dict[str, Any], key: str, default: bool | None = None) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} muss true oder false sein.")
    return value


def _load_simple_config(data: dict[str, Any]) -> BranchConfig:
    unknown = [str(key) for key in data if key not in SIMPLE_KEYS]
    if unknown:
        raise ValueError(f"Unbekannte Einstellung: {', '.join(unknown)}. Erlaubt sind: {', '.join(SIMPLE_KEYS)}.")
    name = str(data.get("PROJEKT_NAME") or "").strip()
    slug = _slug_from_name(name)
    if not slug:
        raise ValueError("PROJEKT_NAME fehlt.")
    terms = list(dict.fromkeys(_list(data.get("SUCHBEGRIFFE"))))
    if not terms:
        raise ValueError("SUCHBEGRIFFE braucht mindestens einen Eintrag.")
    areas = list(dict.fromkeys(_list(data.get("ORTE"))))
    germany_wide = _switch(data, "DE_WEIT")
    test_run = _switch(data, "TESTLAUF", False)
    if test_run and not areas:
        raise ValueError("TESTLAUF ist true, aber ORTE ist leer. Trage einen Ort zum Testen ein.")
    if not germany_wide and not areas:
        raise ValueError("DE_WEIT ist false, aber ORTE ist leer. Trage mindestens einen Ort ein.")
    limit = data.get("MAX_GOOGLE_ANFRAGEN")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0):
        raise ValueError("MAX_GOOGLE_ANFRAGEN muss eine ganze Zahl ab 0 sein (0 = kein Limit).")
    return BranchConfig(
        slug=slug,
        name=name,
        search_terms=terms,
        google_included_type=str(data.get("GOOGLE_KATEGORIE") or "").strip(),
        positive_terms=_list(data.get("PASST")),
        uncertain_terms=_list(data.get("UNSICHER")),
        negative_terms=_list(data.get("PASST_NICHT")),
        areas=areas if test_run or not germany_wide else [],
        test_data=test_run,
        max_requests=limit,
        find_emails=_switch(data, "EMAILS_SUCHEN", True),
    )


def _load_legacy_config(data: dict[str, Any]) -> BranchConfig:
    terms = _list(data.get("search_terms"))
    if not terms:
        raise ValueError("Config must define at least one search term.")
    _validate_slug(str(data["slug"]))
    return BranchConfig(
        slug=str(data["slug"]),
        name=str(data["name"]),
        search_terms=terms,
    )


def load_config(path: str | Path = "config/active.yaml") -> BranchConfig:
    with Path(path).open("r", encoding="utf-8") as handle:
        try:
            data = yaml.safe_load(handle) or {}
        except yaml.YAMLError as exc:
            raise ValueError(f"Config {path} ist kein gueltiges YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Config {path} muss Felder wie 'project' und 'search' enthalten.")
    if any(str(key).isupper() for key in data):
        return _load_simple_config(data)
    if "project" in data or "search" in data:
        return _load_modern_config(data)
    return _load_legacy_config(data)


def find_profiles(config_dir: str | Path = "config") -> dict[str, tuple[Path, BranchConfig]]:
    """Alle gueltigen Suchprofile je Slug. active.yaml gewinnt bei gleichem Slug, dann config/, dann examples/."""
    base = Path(config_dir)
    paths = [base / "active.yaml", *sorted(base.glob("*.yaml")), *sorted((base / "examples").glob("*.yaml"))]
    profiles: dict[str, tuple[Path, BranchConfig]] = {}
    for path in dict.fromkeys(paths):
        if not path.exists():
            continue
        try:
            config = load_config(path)
        except (ValueError, KeyError) as exc:
            LOGGER.warning("ungueltiges Suchprofil %s: %s", path, exc)
            continue
        profiles.setdefault(config.slug, (path, config))
    return profiles
