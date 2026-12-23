from __future__ import annotations

import re
from typing import Any

from scraper.matching.normalize import area_matches, fold_area
from scraper.models import PlaceRecord

DEFAULT_POSITIVE_TERMS = {
    "hair_salon",
    "friseur",
    "friseursalon",
    "herrenfriseur",
    "damenfriseur",
    "barbershop",
    "barber",
    "coiffeur",
}
DEFAULT_UNCERTAIN_TERMS = {"beauty_salon", "spa", "kosmetik", "nails", "nagel", "wimpern"}
DEFAULT_NEGATIVE_TERMS = {"car_repair", "towing", "restaurant", "lodging", "dentist", "doctor", "real_estate_agency"}


def _term_set(config: Any | None, field_name: str, default_terms: set[str]) -> set[str]:
    if config is None:
        return {term.lower() for term in default_terms}
    values = getattr(config, field_name, [])
    return {str(term).lower() for term in values if str(term).strip()}


def _positive_terms(config: Any | None) -> set[str]:
    if config is None:
        return {term.lower() for term in DEFAULT_POSITIVE_TERMS}
    return {term.lower() for term in getattr(config, "effective_positive_terms", [])}


def _contains(term: str, haystack: str) -> bool:
    # Kurze Begriffe nur als ganzes Wort: "spa" soll nicht in "Haarspange" treffen.
    if len(term) <= 4:
        return re.search(rf"\b{re.escape(term)}\b", haystack) is not None
    return term in haystack


def score_relevance(record: PlaceRecord, config: Any | None = None) -> tuple[int, str, str]:
    haystack = " ".join(
        [
            record.firmenname,
            record.google_primary_type,
            record.google_types,
        ]
    ).lower()
    # Der Suchbegriff zaehlt bewusst nicht: Er sagt, wonach gesucht wurde, nicht was gefunden wurde.
    primary_type = record.google_primary_type.lower()
    google_types = {item.strip().lower() for item in record.google_types.split(",")} | {primary_type}
    score = 0
    reasons: list[str] = []
    for term in _positive_terms(config):
        if _contains(term, haystack):
            score += 25 if term in google_types else 15
            reasons.append(f"positiv:{term}")
            if term == primary_type:
                score += 25
                reasons.append(f"haupttyp:{term}")
    for term in _term_set(config, "uncertain_terms", DEFAULT_UNCERTAIN_TERMS):
        if _contains(term, haystack):
            score -= 8
            reasons.append(f"unklar:{term}")
    for term in _term_set(config, "negative_terms", DEFAULT_NEGATIVE_TERMS):
        if _contains(term, haystack):
            score -= 50
            reasons.append(f"negativ:{term}")
    if record.business_status == "CLOSED_PERMANENTLY":
        score -= 100
        reasons.append("geschlossen")
    if not record.google_places_id or not record.firmenname:
        score -= 30
        reasons.append("ungueltige_kerndaten")
    if score >= 25:
        return score, "relevant", ", ".join(reasons)
    if score <= -25:
        return score, "irrelevant", ", ".join(reasons)
    return score, "unklar", ", ".join(reasons)


def _area_status(record: PlaceRecord, entries: list[str], resolved: dict[str, Any]) -> str:
    """"innen", "unsicher" oder "ausserhalb" der Orte aus der Config."""
    names = [record.ort, *record.ortsteil.split(", ")]
    unsure = False
    for entry in entries:
        area = resolved.get(entry)
        if area is None:
            if any(area_matches(entry.partition(",")[0], name) for name in names):
                return "innen"
            continue
        same_city = fold_area(record.ort) == fold_area(area.stadt)
        if not area.ortsteil:
            if fold_area(record.ort) == fold_area(area.name):
                return "innen"
        elif same_city and any(fold_area(name) == fold_area(area.name) for name in names):
            return "innen"
        elif same_city and area.contains(record.breitengrad, record.laengengrad):
            if not record.ortsteil:
                return "innen"  # Google nennt keinen Ortsteil, die Lage passt aber.
            unsure = True
    return "unsicher" if unsure or not record.ort else "ausserhalb"


def classify_record(
    record: PlaceRecord, config: Any | None = None, resolved_areas: dict[str, Any] | None = None
) -> PlaceRecord:
    """resolved_areas: ORTE-Eintrag -> von Google aufgeloester Ort (Area)."""
    areas = getattr(config, "areas", [])
    area_status = _area_status(record, areas, resolved_areas or {}) if areas else "innen"
    if area_status == "unsicher":
        record.pruefgrund = record.pruefgrund or "ort_unsicher"
    score, status, reason = score_relevance(record, config)
    record.relevanz_score = score
    record.relevanz_status = status
    if record.business_status == "CLOSED_PERMANENTLY":
        record.klassifizierung = "aussortiert"
        record.klassifizierung_score = score
        record.klassifizierung_grund = "geschlossen"
        record.aussortiert_grund = "geschlossen"
        record.aussortiert_details = reason
    elif record.land and record.land != "DE":
        record.klassifizierung = "aussortiert"
        record.klassifizierung_score = score
        record.klassifizierung_grund = "ausserhalb_deutschland"
        record.aussortiert_grund = "ausserhalb_deutschland"
        record.aussortiert_details = f"Land: {record.land}"
    elif area_status == "ausserhalb":
        record.klassifizierung = "aussortiert"
        record.klassifizierung_score = score
        record.klassifizierung_grund = "ausserhalb_der_orte"
        record.aussortiert_grund = "ausserhalb_der_orte"
        record.aussortiert_details = f"Ort: {record.ort} {record.ortsteil}".strip()
    elif record.pruefgrund:
        record.klassifizierung = "manuelle_pruefung"
        record.klassifizierung_score = score
        record.klassifizierung_grund = record.pruefgrund
    elif status == "relevant":
        record.klassifizierung = "komplett"
        record.klassifizierung_score = score
        record.klassifizierung_grund = reason or "relevante_branchensignale"
    elif status == "irrelevant":
        record.klassifizierung = "aussortiert"
        record.klassifizierung_score = score
        record.klassifizierung_grund = reason or "irrelevant"
        record.aussortiert_grund = "irrelevant"
        record.aussortiert_details = reason
    else:
        record.klassifizierung = "manuelle_pruefung"
        record.klassifizierung_score = score
        record.klassifizierung_grund = reason or "unklare_branchenzuordnung"
        record.pruefgrund = record.pruefgrund or "unklare_branchenzuordnung"
        record.pruefhinweise = record.pruefhinweise or reason
    return record
