from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from scraper.discovery.google_places import TEXT_SEARCH_URL, GooglePlacesClient, Tile
from scraper.matching.normalize import area_matches, fold_area
from scraper.storage import atomic_write_lines

AREA_FIELD_MASK = "places.displayName,places.types,places.addressComponents,places.viewport"
DISTRICT_TYPES = ("sublocality", "neighborhood", "administrative_area_level_3", "administrative_area_level_4")


@dataclass(frozen=True)
class Area:
    """Ein Eintrag aus ORTE: ganze Stadt/Gemeinde oder nur ein Ortsteil davon."""

    name: str
    stadt: str
    bundesland: str
    ortsteil: bool
    south: float
    west: float
    north: float
    east: float

    @property
    def tile(self) -> Tile:
        return Tile(self.south, self.west, self.north, self.east)

    @property
    def label(self) -> str:
        if self.ortsteil and self.stadt:
            return f"{self.name} (Ortsteil von {self.stadt}, {self.bundesland})"
        return f"{self.name} ({self.bundesland})"

    def contains(self, lat: float | None, lon: float | None) -> bool:
        return lat is not None and lon is not None and self.south <= lat <= self.north and self.west <= lon <= self.east


def _component(place: dict[str, Any], kind: str, text: str = "longText") -> str:
    for component in place.get("addressComponents", []):
        if kind in component.get("types", []):
            return component.get(text, "")
    return ""


def _area_from_place(place: dict[str, Any]) -> Area | None:
    types = place.get("types", [])
    is_city = "locality" in types
    if not is_city and not any(kind.startswith(DISTRICT_TYPES) for kind in types):
        return None  # z.B. ein Geschaeft, das den Ortsnamen im Namen traegt
    viewport = place.get("viewport") or {}
    low, high = viewport.get("low"), viewport.get("high")
    if _component(place, "country", "shortText") != "DE" or not low or not high:
        return None
    city = _component(place, "locality")
    name = (place.get("displayName") or {}).get("text", "")
    return Area(
        name=(city or name) if is_city else name,
        stadt=city,
        bundesland=_component(place, "administrative_area_level_1"),
        ortsteil=not is_city,
        south=low["latitude"],
        west=low["longitude"],
        north=high["latitude"],
        east=high["longitude"],
    )


def _entry_matches(entry: str, area: Area) -> bool:
    name, _, qualifier = entry.partition(",")
    if qualifier.strip() and not any(area_matches(qualifier, value) for value in (area.stadt, area.bundesland)):
        return False
    if area_matches(name, area.name):
        return True
    # "Bielefeld-Brackwede" oder "Berlin Mitte"
    return area.ortsteil and fold_area(name) == f"{fold_area(area.stadt)} {fold_area(area.name)}"


def find_area(client: GooglePlacesClient, entry: str) -> Area:
    """Sucht "Bielefeld", "Brackwede" oder "Mitte, Berlin" bei Google (eine Anfrage)."""
    payload = {"textQuery": f"{entry}, Deutschland", "languageCode": "de", "regionCode": "DE", "pageSize": 20}
    places = client._post(TEXT_SEARCH_URL, payload, AREA_FIELD_MASK).get("places", [])
    matches = [area for area in map(_area_from_place, places) if area and _entry_matches(entry, area)]
    if not matches:
        raise ValueError(
            f"Ort '{entry}' aus ORTE wurde in Deutschland nicht gefunden. "
            "Bitte Schreibweise pruefen oder genauer angeben, z.B. 'Brackwede, Bielefeld'."
        )
    wanted = fold_area(entry.partition(",")[0])
    matches = [area for area in matches if fold_area(area.name) == wanted] or matches
    best = matches[0]
    options = list(dict.fromkeys(area.label for area in matches if area.ortsteil))
    if best.ortsteil and len({fold_area(area.stadt) for area in matches}) > 1:
        raise ValueError(f"Ort '{entry}' gibt es mehrfach: {'; '.join(options)}. Bitte Stadt dazuschreiben: '{entry}, {best.stadt}'.")
    return best


def load_areas(path: str | Path) -> dict[str, Area]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return {entry: Area(**area) for entry, area in data.items()}
    except (FileNotFoundError, json.JSONDecodeError, TypeError, AttributeError):
        return {}


def resolve_areas(client: GooglePlacesClient, entries: list[str], cache_path: str | Path) -> list[Area]:
    """Alle Orte pruefen, bevor die eigentliche Suche beginnt. Bekannte Orte kosten keine Anfrage."""
    known = load_areas(cache_path)
    for entry in entries:
        if entry not in known:
            known[entry] = find_area(client, entry)
            data = {key: asdict(area) for key, area in known.items()}
            atomic_write_lines(cache_path, [json.dumps(data, ensure_ascii=False, indent=2) + "\n"])
    return list(dict.fromkeys(known[entry] for entry in entries))
