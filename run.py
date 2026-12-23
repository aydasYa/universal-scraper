from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import warnings
from collections import Counter
from dataclasses import replace
from pathlib import Path
from textwrap import dedent

# Das macOS-System-Python meldet sonst bei jedem Befehl eine harmlose LibreSSL-Warnung.
warnings.filterwarnings("ignore", message=".*OpenSSL.*")

from dotenv import load_dotenv
from openpyxl import load_workbook

from scraper.config import find_profiles, load_config
from scraper.costs import TEXT_SEARCH_NEW_ENTERPRISE, estimate_google_places_cost
from scraper.discovery.areas import load_areas, resolve_areas
from scraper.discovery.google_places import (
    GoogleApiFatalError,
    GooglePlacesClient,
    RequestLimitReached,
    Tile,
    discover_google_places,
    germany_tiles,
    remaining_requests,
)
from scraper.pipeline import NoRawDataError, process_raw_to_outputs

DEFAULT_MAX_REQUESTS = 1000
TEST_MAX_REQUESTS = 20
MAX_SPLIT_DEPTH = 3


COMMAND_GUIDE = """\
Empfohlene Aufrufe:
  python main.py commands
      Zeigt diese Kurzuebersicht.

  python main.py check
      Prueft Config, API-Key und vorhandene Daten. Mit --online zusaetzlich eine Minimalanfrage an Google.

  python main.py projects
      Zeigt alle Suchprofile. Auswahl bei jedem Befehl mit --project <slug>.

  python main.py plan
      Lauf aus der Config (DE_WEIT oder ORTE) planen und Kosten schaetzen, ohne API-Aufruf.

  python main.py run
      Startet die Suche aus der Config. Fragt vor dem Start nach und setzt nach Abbruch fort.
      Stoppt bei MAX_GOOGLE_ANFRAGEN, sonst nach 1000 Google-Anfragen.
      Anderes Limit mit --max-requests 500, ohne Limit mit --max-requests 0.

  python main.py status
      Zeigt Fortschritt, Fehler und Trefferzahlen.

  python main.py export
      Vorhandene Rohdaten schnell zu Excel verarbeiten, ohne Google und ohne Website-Crawling.

  python main.py enrich
      Wie export, durchsucht zusaetzlich die Websites nach E-Mails.

Kompatible Langform-Beispiele:
  python main.py --skip-discovery --skip-email
  python main.py --skip-discovery --contact-timeout 5 --contact-workers 4
  python main.py --country germany --full-run --dry-run
  python main.py --country germany --full-run --resume

Discovery-Feintuning:
  --no-smart-split
      Schaltet die Duplikat-/Kostenbremse beim Kachelsplitting aus.
  --split-min-new-place-ids 8 --split-min-new-ratio 0.15
      Eine dichte Unterkachel wird nur weiter geteilt, wenn sie genug neue Place IDs liefert.
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Universeller Google-Places-Standort-Scraper",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=dedent(COMMAND_GUIDE),
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=["commands", "check", "projects", "plan", "run", "status", "export", "enrich"],
        help="Einfacher Modus. Nutze 'commands' fuer die wichtigsten Aufrufe.",
    )
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--config", default="config/active.yaml", help="Projekt-Konfiguration mit Suchprofil und Suchbegriffen.")
    profile.add_argument("--project", help="Suchprofil per Slug waehlen, z.B. juweliere_de. Siehe 'projects'.")
    parser.add_argument(
        "--max-requests",
        type=int,
        help="Hoechstzahl Google-Anfragen pro Lauf. Standard: MAX_GOOGLE_ANFRAGEN aus der Config, sonst 1000, bei TESTLAUF hoechstens 20. 0 = kein Limit.",
    )
    parser.add_argument("--yes", action="store_true", help="Rueckfrage bei 'run' ueberspringen.")
    parser.add_argument("--online", action="store_true", help="Bei 'check' den Key mit einer Minimalanfrage an Google testen.")
    parser.add_argument(
        "--strict-area",
        action="store_true",
        help="Experimentell: Google liefert nur Treffer innerhalb der Kachel statt nur bevorzugt.",
    )
    parser.add_argument("--raw-dir", help="Ordner mit Google-Places-Rohdaten. Default: data/projects/<slug>/raw/google_places.")
    parser.add_argument("--processed-dir", help="Ordner fuer verarbeitete JSONL-Daten. Default: data/projects/<slug>/processed.")
    parser.add_argument("--final-dir", help="Ordner fuer finale XLSX-Dateien. Default: data/projects/<slug>/final.")
    parser.add_argument("--reports-dir", help="Ordner fuer Reports. Default: data/projects/<slug>/reports.")
    parser.add_argument("--country", choices=["germany"], help="Zielland fuer bewussten Full Run.")
    parser.add_argument("--full-run", action="store_true", help="Muss fuer den Deutschlandlauf explizit gesetzt werden.")
    parser.add_argument("--dry-run", action="store_true", help="Nur geplante Abfragen anzeigen, keine API anfragen.")
    parser.add_argument("--limit-tiles", type=int, help="Maximale Anzahl Basiskacheln pro Keyword.")
    parser.add_argument("--resume", action="store_true", help="Erfolgreiche Keyword/Kachel-Checkpoints ueberspringen.")
    parser.add_argument("--skip-discovery", action="store_true", help="Nur vorhandene Rohdaten weiterverarbeiten.")
    parser.add_argument("--skip-email", action="store_true", help="Website-Crawling fuer E-Mail-Adressen ueberspringen.")
    parser.add_argument(
        "--google-checkpoint",
        help="JSONL-Checkpoint-Datei fuer Google-Places-Discovery. Default: data/projects/<slug>/checkpoints/google_places.jsonl.",
    )
    parser.add_argument(
        "--no-smart-split",
        dest="smart_split",
        action="store_false",
        help="Dichte Unterkacheln auch dann weiter teilen, wenn sie kaum neue Place IDs liefern.",
    )
    parser.set_defaults(smart_split=True)
    parser.add_argument(
        "--split-min-new-place-ids",
        type=int,
        default=8,
        help="Mindestzahl neuer Place IDs, damit eine dichte Unterkachel weiter geteilt wird.",
    )
    parser.add_argument(
        "--split-min-new-ratio",
        type=float,
        default=0.15,
        help="Mindestanteil neuer Place IDs, damit eine dichte Unterkachel weiter geteilt wird.",
    )
    parser.add_argument("--contact-timeout", type=int, default=5, help="Timeout pro Website-Unterseite im E-Mail-Enrichment.")
    parser.add_argument("--contact-workers", type=int, default=4, help="Parallele Website-Pruefungen fuer E-Mail-Enrichment.")
    parser.add_argument(
        "--contact-checkpoint",
        help="JSONL-Checkpoint-Datei fuer E-Mail-Enrichment. Default: data/projects/<slug>/checkpoints/contact_enrichment.jsonl.",
    )
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"], help="Detailgrad der Logs.")
    parser.add_argument(
        "--ignore-free-cap",
        action="store_true",
        help="Kosten ohne monatlichen Google-Free-Cap schaetzen.",
    )
    args = parser.parse_args()
    if args.max_requests is not None and args.max_requests < 0:
        parser.error("--max-requests darf nicht negativ sein.")
    if args.limit_tiles is not None and args.limit_tiles < 1:
        parser.error("--limit-tiles muss mindestens 1 sein.")
    return args


def print_command_guide() -> None:
    print(dedent(COMMAND_GUIDE).strip())


def apply_command_defaults(args: argparse.Namespace) -> None:
    if args.command == "export":
        args.skip_discovery = True
        args.skip_email = True
    elif args.command == "enrich":
        args.skip_discovery = True
        args.skip_email = False
    elif args.command == "plan":
        args.country = args.country or "germany"
        args.full_run = True
        args.dry_run = True
    elif args.command == "run":
        args.country = args.country or "germany"
        args.full_run = True
        args.resume = True


def apply_config_defaults(args: argparse.Namespace, config) -> None:
    """Reihenfolge: Terminal-Option, dann Config, dann Standard."""
    if args.max_requests is None:
        args.max_requests = DEFAULT_MAX_REQUESTS if config.max_requests is None else config.max_requests
        if config.test_data:
            args.max_requests = min(args.max_requests or TEST_MAX_REQUESTS, TEST_MAX_REQUESTS)
    args.max_requests = args.max_requests or None
    if not config.find_emails and args.command != "enrich":
        args.skip_email = True


def area_text(config) -> str:
    if not config.areas:
        return "ganz Deutschland"
    label = "Ort" if len(config.areas) == 1 else "Orte"
    return f"{len(config.areas)} {label} ({'; '.join(config.areas)})"


def apply_project_paths(args: argparse.Namespace, config) -> None:
    args.raw_dir = args.raw_dir or str(config.raw_dir)
    args.processed_dir = args.processed_dir or str(config.processed_dir)
    args.final_dir = args.final_dir or str(config.final_dir)
    args.reports_dir = args.reports_dir or str(config.reports_dir)
    args.google_checkpoint = args.google_checkpoint or str(config.google_checkpoint_path)
    args.contact_checkpoint = args.contact_checkpoint or str(config.contact_checkpoint_path)


def print_test_banner(config) -> None:
    if config.test_data:
        print("\n" + "#" * 60)
        print("###  TESTLAUF - KEINE VOLLSTAENDIGE LISTE  ###")
        print(f"###  Nur ORTE, hoechstens {TEST_MAX_REQUESTS} Google-Anfragen, eigener Ordner 'test'")
        print("###  Fuer den echten Lauf in der Config: TESTLAUF: false")
        print("#" * 60)


def print_run_summary(args: argparse.Namespace, config, tile_count: int) -> None:
    mode = args.command or "flags"
    print_test_banner(config)
    print(f"Laufmodus: {mode}{' (TESTLAUF)' if config.test_data else ''}")
    print(f"Projekt: {config.name} ({config.slug})")
    if config.category:
        print("Kategorie:", config.category)
    print("Gebiet:", area_text(config))
    print("Suchbegriffe:", ", ".join(config.search_terms))
    if config.google_included_type:
        print("Google Type-Filter:", config.google_included_type)
    print("Rohdaten:", args.raw_dir)
    print("Outputs:", args.final_dir)
    print("Reports:", args.reports_dir)
    if args.skip_discovery:
        print("Google Discovery: aus, vorhandene Rohdaten werden genutzt.")
    else:
        if args.dry_run:
            print("Google Discovery: geplant, aber im Dry Run kein API-Aufruf.")
        else:
            print("Google Discovery: an.")
        print("Grundkacheln:", tile_count)
        print("Google-Checkpoint:", args.google_checkpoint)
        if args.smart_split:
            print(
                "Smart-Split: an "
                f"(min neue Place IDs={args.split_min_new_place_ids}, min Anteil={args.split_min_new_ratio:.2f})."
            )
        else:
            print("Smart-Split: aus.")
    if args.dry_run:
        print("E-Mail-Enrichment:", "aus." if args.skip_email else "an, aber nicht in dieser Vorschau.")
    elif args.skip_email:
        print("E-Mail-Enrichment: aus.")
    else:
        print(f"E-Mail-Enrichment: an, timeout={args.contact_timeout}s, workers={max(1, args.contact_workers)}.")
        print("Contact-Checkpoint:", args.contact_checkpoint)
    sys.stdout.flush()


def _count_jsonl(path: Path, field: str) -> Counter:
    """Letzter Stand je Checkpoint-Schluessel, gezaehlt nach Status."""
    latest: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if record.get(field):
                latest[record[field]] = record.get("status", "")
    return Counter(latest.values())


def _raw_count(config) -> int:
    return sum(
        1
        for path in config.raw_dir.glob("*.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )


def show_projects() -> int:
    print("Suchprofile:")
    for slug, (path, config) in find_profiles().items():
        print(f"  {slug:<22} {config.name}  ({path}, {_raw_count(config)} Rohtreffer)")
    print("\nAuswahl: python main.py plan --project <slug>")
    return 0


def show_status(config) -> int:
    print(f"Projekt: {config.name} ({config.slug})")
    for title, current in (("Hauptlauf", replace(config, test_data=False)), ("Testlauf", replace(config, test_data=True))):
        google = _count_jsonl(current.google_checkpoint_path, "key")
        contacts = _count_jsonl(current.contact_checkpoint_path, "website")
        print(f"\n{title}:")
        print(f"  Google-Suchen: {google['done']} fertig, {google['error'] + google['partial']} fehlerhaft, {google['started']} offen")
        print(f"  Rohtreffer: {_raw_count(current)}")
        print(f"  Websites: {contacts['done']} geprueft, {contacts['error']} nicht erreichbar")
        for name in ("alles_komplett", "manuelle_pruefung", "aussortiert"):
            path = current.final_dir / f"{name}.xlsx"
            if path.exists():
                workbook = load_workbook(path)
                print(f"  {name}.xlsx: {workbook.active.max_row - 1} Zeilen")
            else:
                print(f"  {name}.xlsx: noch nicht erstellt")
    return 0


def run_check(config, config_path: str | Path, online: bool) -> int:
    ready = True
    print(f"[OK] Config: {config_path} -> {config.name} ({config.slug})")
    print("     Gebiet:", area_text(config))
    print("     TESTLAUF:", "ja, hoechstens 20 Google-Anfragen" if config.test_data else "nein")
    print("     Suchbegriffe:", ", ".join(config.search_terms))
    if not config.google_included_type and not config.positive_terms:
        print("[!]  Weder GOOGLE_KATEGORIE noch PASST gesetzt: Viele Treffer landen in der manuellen Pruefung.")
    if os.getenv("PLACES_API_KEY", "").strip():
        print("[OK] API-Key ist eingetragen.")
        if online:
            try:
                GooglePlacesClient(max_retries=1).check_access()
                print("[OK] Google akzeptiert den Key.")
            except Exception as exc:
                ready = False
                print(f"[FEHLER] Google-Test fehlgeschlagen: {exc}")
        else:
            print("     Ob Google ihn akzeptiert, prueft: python main.py check --online")
    else:
        ready = False
        print("[FEHLER] PLACES_API_KEY fehlt. Datei .env anlegen (cp .env.example .env) und den Key eintragen.")
    count = _raw_count(config)
    print(f"[OK] Rohdaten: {count} Treffer." if count else "[!]  Noch keine Rohdaten: 'export' und 'enrich' brauchen zuerst einen Google-Lauf.")
    print("\nBereit fuer Google-Abfragen." if ready else "\nNoch nicht bereit fuer Google-Abfragen.")
    return 0 if ready else 1


def _dollar(requests: int) -> str:
    cost = estimate_google_places_cost(requests, include_monthly_free_cap=False)["total_cost_usd"]
    return f"{cost:.2f}".replace(".", ",") + " $"


def print_costs(args: argparse.Namespace, minimum: int, maximum: int) -> None:
    limit = args.max_requests
    low = min(minimum, limit) if limit else minimum
    high = min(maximum, limit) if limit else maximum
    free = TEXT_SEARCH_NEW_ENTERPRISE.free_cap
    print("\n" + "=" * 60)
    print("KOSTEN VOR DEM START (Schaetzung)")
    print("=" * 60)
    if not maximum:
        print("Alles schon abgefragt: keine neuen Google-Anfragen, keine Kosten.")
    else:
        print(f"Google-Anfragen:    {low} bis hoechstens {high}")
        print(f"Kosten:             {_dollar(low)} bis hoechstens {_dollar(high)}")
        if not args.ignore_free_cap:
            rest = f"0 $ bis {_dollar(max(0, high - free))}"
            print(f"Mit Freikontingent: {'0 $' if high <= free else rest}, wenn deine {free} freien Anfragen im Monat noch unverbraucht sind")
        print("Dein Limit:        ", f"{limit} Anfragen, danach stoppt der Lauf" if limit else "KEINS")
        print("Warum eine Spanne:  Wenige Treffer (Ortsteil, Kleinstadt) liegen eher unten, Grossstaedte eher oben.")
        if limit and minimum > limit:
            print(f"ACHTUNG:            Das Limit reicht nicht. Noetig sind mindestens {minimum} Anfragen.")
        elif limit and maximum > limit:
            print(f"Hinweis:            Ohne Limit waeren theoretisch bis zu {maximum} Anfragen moeglich.")
        print("Preisstand:         35 $ je 1000 Anfragen laut Programm. Verbindlich ist die Google-Abrechnung.")
    print("=" * 60)
    sys.stdout.flush()


def confirm_run() -> bool:
    try:
        return input("\nMit diesen Kosten starten? Dann 'ja' eingeben: ").strip().lower() == "ja"
    except EOFError:
        return False


def _main() -> int:
    args = parse_args()
    if args.command == "commands":
        print_command_guide()
        return 0

    logging.basicConfig(level=getattr(logging, args.log_level), format="%(levelname)s %(message)s", stream=sys.stdout)
    load_dotenv()
    if args.command == "projects":
        return show_projects()
    apply_command_defaults(args)
    if args.project:
        profiles = find_profiles()
        if args.project not in profiles:
            raise ValueError(f"Suchprofil '{args.project}' nicht gefunden. Vorhanden: {', '.join(profiles)}")
        config_path, config = profiles[args.project]
    else:
        config_path, config = args.config, load_config(args.config)
    if args.command == "check":
        return run_check(config, config_path, args.online)
    if args.command == "status":
        return show_status(config)
    apply_project_paths(args, config)
    apply_config_defaults(args, config)
    if args.country == "germany" and args.full_run:
        if (config.areas or config.test_data) and args.command not in {"plan", "run"}:
            raise ValueError("DE_WEIT ist false. Starte die Ortssuche mit: python main.py run")
        tiles = [] if config.areas else germany_tiles()
    elif args.skip_discovery:
        tiles = []
    else:
        raise SystemExit("Bitte einen Befehl angeben, z.B. python main.py plan. Uebersicht: python main.py commands")

    known_areas = load_areas(config.areas_path) if config.areas else {}
    new_areas = [entry for entry in config.areas if entry not in known_areas]
    if config.areas:
        tiles = list(dict.fromkeys(known_areas[entry].tile for entry in config.areas if entry in known_areas))
    print_run_summary(args, config, len(tiles) + len(new_areas))
    minimum = maximum = 0
    if not args.skip_discovery:
        # Platzhalter fuer Orte, deren Grenzen Google noch nicht geliefert hat.
        placeholders = [Tile(-1, index, 0, index + 1) for index in range(len(new_areas))]
        minimum, maximum = remaining_requests(
            config.search_terms,
            (tiles + placeholders)[: args.limit_tiles],
            args.google_checkpoint,
            resume=args.resume or args.command == "plan",
            max_split_depth=MAX_SPLIT_DEPTH,
            included_type=config.google_included_type,
        )
        minimum += len(new_areas)  # je neuer Ort eine Anfrage fuer die Grenzen
        maximum += len(new_areas)
        print_costs(args, minimum, maximum)
    if args.dry_run:
        print("Dry Run: keine API-Aufrufe, keine Output-Dateien geschrieben.")
        return 0
    discovery = None
    if not args.skip_discovery:
        client = GooglePlacesClient(max_requests=args.max_requests, strict_area=args.strict_area or bool(config.areas))
        if args.command == "run" and maximum and not args.yes and not confirm_run():
            print("Nicht gestartet.")
            return 1
        if config.areas:
            areas = resolve_areas(client, config.areas, config.areas_path)
            print("Gefundene Orte:", "; ".join(area.label for area in areas))
            tiles = [area.tile for area in areas]
        discovery = discover_google_places(
            config.search_terms,
            tiles,
            raw_dir=args.raw_dir,
            checkpoint_path=args.google_checkpoint,
            resume=args.resume,
            limit_tiles=args.limit_tiles,
            max_split_depth=MAX_SPLIT_DEPTH,
            smart_split=args.smart_split,
            split_min_new_place_ids=args.split_min_new_place_ids,
            split_min_new_ratio=args.split_min_new_ratio,
            included_type=config.google_included_type,
            client=client,
        )
        print(f"Google-Anfragen in diesem Lauf: {client.request_count}")
    stats = process_raw_to_outputs(
        config,
        raw_dir=args.raw_dir,
        processed_dir=args.processed_dir,
        final_dir=args.final_dir,
        reports_dir=args.reports_dir,
        enrich_email=not args.skip_email,
        contact_checkpoint_path=args.contact_checkpoint,
        contact_timeout=args.contact_timeout,
        contact_workers=args.contact_workers,
    )
    print_test_banner(config)
    print("\nTESTLAUF fertig:" if config.test_data else "\nFertig:")
    print(f"  {stats['komplett']} komplett, {stats['manuelle_pruefung']} zu pruefen, {stats['aussortiert']} aussortiert")
    print(f"  {stats['mit_website']} mit Website, {stats['mit_email']} mit E-Mail")
    print(f"  E-Mails: {stats['email_ok']} ok, {stats['email_unsicher']} unsicher, {stats['email_ungueltig']} ungueltig")
    print("  Excel:", Path(args.final_dir).resolve() / "alles_komplett.xlsx")
    if discovery and discovery.limit_reached:
        print("ACHTUNG: Anfragelimit erreicht, die Liste ist noch unvollstaendig. Ein erneuter Aufruf von 'run' setzt fort.")
    if discovery and discovery.errors:
        print(f"ACHTUNG: {discovery.errors} Google-Suchen fehlgeschlagen. Ein erneuter Lauf mit --resume wiederholt sie.")
    return 0


def main() -> int:
    try:
        return _main()
    except (GoogleApiFatalError, RequestLimitReached, NoRawDataError, ValueError, FileNotFoundError) as exc:
        print(f"\nFEHLER: {exc}")
        if isinstance(exc, GoogleApiFatalError):
            print("Bereits geladene Rohdaten bleiben erhalten. Excel-Dateien wurden nicht veraendert.")
        return 1
    except KeyboardInterrupt:
        print(
            "\nAbbruch erkannt. Fertige Discovery- und Contact-Schritte bleiben in den Checkpoints; "
            "finale Dateien werden nur nach vollstaendigem Schreiben ersetzt."
        )
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
