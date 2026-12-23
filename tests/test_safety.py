from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dns.resolver
import requests
from openpyxl import load_workbook

import run
from scraper.config import BranchConfig, find_profiles, load_config
from scraper.discovery.areas import find_area
from scraper.discovery.google_places import (
    CheckpointStore,
    GoogleApiFatalError,
    GooglePlacesClient,
    Tile,
    discover_google_places,
    germany_tiles,
)
from scraper.enrichment.contacts import MAX_ATTEMPTS, Page, enrich_contacts, extract_emails, inspect_website
from scraper.enrichment.validation import accepts_mail
from scraper.matching.relevance import classify_record
from scraper.models import PlaceRecord
from scraper.pipeline import NoRawDataError, process_raw_to_outputs, record_from_google_raw

ROOT = Path(__file__).resolve().parent.parent
ACTIVE = load_config(ROOT / "config" / "examples" / "friseursalons_de.yaml")
JEWELRY = load_config(ROOT / "config" / "examples" / "juweliere_de.yaml")
BERLIN = Tile(52.43, 13.28, 52.57, 13.53)
POST = "scraper.discovery.google_places.requests.post"
FETCH = "scraper.enrichment.contacts._fetch"
MAIL_DNS = "scraper.enrichment.contacts.accepts_mail"


class Response:
    def __init__(self, status: int = 200, data: dict | None = None):
        self.status_code = status
        self.data = data or {}

    def json(self) -> dict:
        return self.data

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


def place(place_id: str, name: str = "Salon Eins", types: tuple = ("hair_salon",), country: str = "DE") -> dict:
    return {
        "id": place_id,
        "displayName": {"text": name},
        "formattedAddress": "Weg 1, 10115 Berlin",
        "addressComponents": [{"shortText": country, "types": ["country", "political"]}],
        "types": list(types),
        "primaryType": types[0],
        "businessStatus": "OPERATIONAL",
    }


def page(prefix: str, count: int = 20, token: str = "") -> Response:
    data: dict = {"places": [place(f"{prefix}{index}") for index in range(count)]}
    if token:
        data["nextPageToken"] = token
    return Response(200, data)


def in_city(place_id: str, ort: str) -> dict:
    item = place(place_id, f"Salon {place_id}")
    item["addressComponents"].append({"longText": ort, "types": ["locality"]})
    return item


def city(name: str, state: str, south: float, district_of: str = "") -> Response:
    components = [
        {"longText": district_of or name, "types": ["locality"]},
        {"longText": state, "types": ["administrative_area_level_1"]},
        {"shortText": "DE", "types": ["country"]},
    ]
    types = ["sublocality_level_1", "sublocality", "political"] if district_of else ["locality", "political"]
    viewport = {"low": {"latitude": south, "longitude": 8.0}, "high": {"latitude": south + 0.2, "longitude": 8.2}}
    return Response(200, {"places": [{"displayName": {"text": name}, "types": types, "addressComponents": components, "viewport": viewport}]})


def classify(item: dict, config: BranchConfig = ACTIVE, keyword: str = "Damenfriseur") -> str:
    return classify_record(record_from_google_raw({"keyword": keyword, "details": item}), config).klassifizierung


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        sleeper = patch("scraper.discovery.google_places.time.sleep")
        sleeper.start()
        self.addCleanup(sleeper.stop)


class DiscoveryTests(TempDirCase):
    def discover(self, client: GooglePlacesClient, tiles: list[Tile] | None = None, terms: tuple = ("Friseursalon",), **kw):
        return discover_google_places(
            terms, tiles or [BERLIN], self.base / "raw", self.base / "google.jsonl", client=client, **kw
        )

    def test_bad_key_stops_after_first_request(self) -> None:
        denied = Response(403, {"error": {"message": "API key invalid"}})
        with patch(POST, return_value=denied) as post, self.assertRaisesRegex(GoogleApiFatalError, "API key invalid"):
            self.discover(GooglePlacesClient("bad"), germany_tiles())
        self.assertEqual(post.call_count, 1)

    def test_offline_stops_after_five_failed_searches(self) -> None:
        with patch(POST, side_effect=requests.ConnectionError("offline")) as post, self.assertRaises(GoogleApiFatalError):
            self.discover(GooglePlacesClient("k", max_retries=1), germany_tiles())
        self.assertEqual(post.call_count, 5)

    def test_request_limit_counts_retries_and_is_never_exceeded(self) -> None:
        with patch(POST, return_value=Response(503)) as post:
            result = self.discover(GooglePlacesClient("k", max_requests=2), germany_tiles())
        self.assertEqual(post.call_count, 2)
        self.assertTrue(result.limit_reached)

    def test_limit_keeps_loaded_pages_and_resume_repeats_tile(self) -> None:
        with patch(POST, side_effect=[page("a", token="next")]):
            result = self.discover(GooglePlacesClient("k", max_requests=1))
        self.assertTrue(result.limit_reached)
        self.assertEqual(len(result.records), 20)
        self.assertFalse(CheckpointStore(self.base / "google.jsonl").is_done("Friseursalon", BERLIN))
        with patch(POST, side_effect=[page("a", token="next"), page("b")]):
            result = self.discover(GooglePlacesClient("k"))
        self.assertEqual(len(result.records), 40)
        self.assertTrue(CheckpointStore(self.base / "google.jsonl").is_done("Friseursalon", BERLIN))

    def test_failed_second_page_keeps_first_page(self) -> None:
        with patch(POST, side_effect=[page("a", token="next"), Response(500)]):
            result = self.discover(GooglePlacesClient("k", max_retries=1))
        self.assertEqual((len(result.records), result.errors), (20, 1))

    def test_keyword_with_slash_is_a_safe_filename(self) -> None:
        with patch(POST, return_value=page("a", 1)):
            self.discover(GooglePlacesClient("k"), terms=("Uhren/Schmuck",))
        self.assertEqual(len(list((self.base / "raw").glob("uhren_schmuck_*.jsonl"))), 1)

    def test_strict_area_uses_restriction(self) -> None:
        with patch(POST, return_value=page("a", 1)) as post:
            GooglePlacesClient("k", strict_area=True).text_search("X", Tile(1, 2, 3, 4))
        payload = post.call_args.kwargs["json"]
        self.assertNotIn("locationBias", payload)
        self.assertEqual(payload["locationRestriction"]["rectangle"]["low"], {"latitude": 1, "longitude": 2})


class ClassificationTests(unittest.TestCase):
    def test_search_term_alone_is_no_signal(self) -> None:
        self.assertEqual(classify(place("1", "Baumarkt Mueller", ("hardware_store",))), "manuelle_pruefung")
        self.assertEqual(classify(place("1", "Pizzeria", ("restaurant",))), "aussortiert")

    def test_real_businesses_stay_complete_without_keyword_in_name(self) -> None:
        self.assertEqual(classify(place("1", "Maria", ("hair_salon", "beauty_salon", "spa", "nail_salon"))), "komplett")
        self.assertEqual(classify(place("1", "Kings", ("barber_shop",))), "komplett")
        self.assertEqual(classify(place("1", "Schmidt", ("jewelry_store", "store")), JEWELRY), "komplett")

    def test_short_terms_match_whole_words_only(self) -> None:
        record = classify_record(record_from_google_raw({"details": place("1", "Haarspange")}), ACTIVE)
        self.assertNotIn("unklar:spa", record.klassifizierung_grund)

    def test_foreign_country_is_discarded(self) -> None:
        self.assertEqual(classify(place("1", country="AT")), "aussortiert")
        old = {**place("1"), "addressComponents": [], "formattedAddress": "Ring 1, 1010 Wien, Österreich"}
        self.assertEqual(classify(old), "aussortiert")


class ExportTests(TempDirCase):
    def test_empty_raw_data_keeps_existing_workbook(self) -> None:
        raw_dir = self.base / "raw"
        raw_dir.mkdir()
        (raw_dir / "a.jsonl").write_text(json.dumps({"keyword": "Friseursalon", "details": place("1")}) + "\n")
        paths = dict(
            processed_dir=self.base / "p", final_dir=self.base / "f", reports_dir=self.base / "r", enrich_email=False
        )
        process_raw_to_outputs(ACTIVE, raw_dir=raw_dir, **paths)
        with self.assertRaises(NoRawDataError):
            process_raw_to_outputs(ACTIVE, raw_dir=self.base / "leer", **paths)
        sheet = load_workbook(self.base / "f" / "alles_komplett.xlsx").active
        self.assertEqual(sheet.max_row, 2)
        headers = [cell.value for cell in sheet[1]]
        self.assertEqual(headers[headers.index("anzahl_suchbegriffe") + 1], "kw_herrenfriseur")
        self.assertEqual(sheet.cell(2, headers.index("land") + 1).value, "DE")


class ContactTests(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.dns = patch(MAIL_DNS, side_effect=lambda domain: "tot" not in domain).start()
        self.addCleanup(patch.stopall)

    def inspect(self, pages: dict[str, str], website: str = "https://salon-maria.de", final: str = ""):
        def fetch(url: str, **_: object) -> Page:
            path = url.split("/", 3)[3]
            if path not in pages:
                raise requests.HTTPError("404")
            return Page(pages[path], final or url)

        with patch(FETCH, side_effect=fetch) as self.fetch:
            result = inspect_website(website)
        email = result.candidate
        return result.status, email and email.email, email and email.email_status

    def test_own_domain_beats_agency(self) -> None:
        pages = {"": "info@agentur-web.de info@salon-maria.de"}
        self.assertEqual(self.inspect(pages), ("ok", "info@salon-maria.de", "ok"))

    def test_only_foreign_domain_is_unsure(self) -> None:
        self.assertEqual(self.inspect({"": "info@agentur-web.de"}), ("ok", "info@agentur-web.de", "unsicher"))

    def test_freemail_is_accepted(self) -> None:
        self.assertEqual(self.inspect({"": "maria@gmx.de info@agentur-web.de"}), ("ok", "maria@gmx.de", "ok"))

    def test_impressum_is_checked_before_deciding(self) -> None:
        pages = {"": "datenschutz@salon-maria.de", "impressum": "info@salon-maria.de"}
        self.assertEqual(self.inspect(pages), ("ok", "info@salon-maria.de", "ok"))

    def test_linked_impressum_is_followed(self) -> None:
        pages = {"": '<a href="/seiten/recht.html">Impressum</a>', "seiten/recht.html": "info@salon-maria.de"}
        self.assertEqual(self.inspect(pages), ("ok", "info@salon-maria.de", "ok"))
        self.assertEqual(self.fetch.call_count, 2)

    def test_dead_mail_domain_is_last_choice_and_marked(self) -> None:
        self.assertEqual(self.inspect({"": "info@tot.de maria@gmx.de"}, "https://tot.de"), ("ok", "maria@gmx.de", "ok"))
        self.assertEqual(self.inspect({"": "info@tot.de"}, "https://tot.de"), ("ok", "info@tot.de", "ungueltig"))

    def test_unclear_dns_is_unsure(self) -> None:
        self.dns.side_effect = lambda domain: None
        self.assertEqual(self.inspect({"": "info@salon-maria.de"}), ("ok", "info@salon-maria.de", "unsicher"))

    def test_redirect_target_counts_as_own_domain(self) -> None:
        result = self.inspect({"": "info@maria-hair.de"}, final="https://www.maria-hair.de/")
        self.assertEqual(result, ("ok", "info@maria-hair.de", "ok"))

    def test_special_websites_get_a_status_and_no_email(self) -> None:
        self.assertEqual(self.inspect({}, "https://www.facebook.com/maria"), ("social_media", None, None))
        self.assertEqual(self.fetch.call_count, 0)
        self.assertEqual(self.inspect({}, "https://www.treatwell.de/ort/maria"), ("portal", None, None))
        parked = {"": "Diese Domain steht zum Verkauf. kontakt@domainhandel.de"}
        self.assertEqual(self.inspect(parked), ("geparkt", None, None))
        self.assertEqual(self.inspect({"": "x"}, final="https://sedo.com/search"), ("geparkt", None, None))

    def test_status_is_exported_and_reused_without_network(self) -> None:
        path = self.base / "contact.jsonl"
        make = lambda: [PlaceRecord(website="https://salon-a.de"), PlaceRecord(website="https://weg.de"), PlaceRecord()]

        def fetch(url: str, **_: object) -> Page:
            if "weg.de" in url:
                raise requests.ConnectionError("offline")
            return Page("info@salon-a.de", url)

        first = make()
        with patch(FETCH, side_effect=fetch):
            enrich_contacts(first, path)
        self.assertEqual([r.website_status for r in first], ["ok", "nicht_erreichbar", "keine_website"])
        again = make()
        with patch(FETCH) as unused:
            enrich_contacts(again, path, fetch_missing=False)
        unused.assert_not_called()
        self.assertEqual((again[0].email, again[0].email_status, again[0].website_status), ("info@salon-a.de", "ok", "ok"))
        self.assertEqual(again[1].website_status, "nicht_erreichbar")

    def test_old_checkpoint_without_status_is_checked_again(self) -> None:
        (self.base / "contact.jsonl").write_text('{"website": "https://salon-a.de", "status": "done", "email": "x@alt.de"}\n')
        with patch(FETCH, return_value=Page("info@salon-a.de", "https://www.salon-a.de/")):
            self.assertEqual(self.enrich(), "info@salon-a.de")

    def enrich(self) -> str:
        record = PlaceRecord(firmenname="A", website="https://www.salon-a.de")
        enrich_contacts([record], self.base / "contact.jsonl")
        return record.email

    def test_unreachable_website_is_retried(self) -> None:
        with patch(FETCH, side_effect=requests.ConnectionError("offline")) as fetch:
            self.assertEqual(self.enrich(), "")
        self.assertEqual(fetch.call_count, 1)
        with patch(FETCH, return_value=Page("info@salon-a.de", "https://www.salon-a.de/")) as fetch:
            self.assertEqual(self.enrich(), "info@salon-a.de")
        self.assertEqual(fetch.call_args.args[0], "https://www.salon-a.de/")

    def test_dead_website_is_given_up_after_max_attempts(self) -> None:
        with patch(FETCH, side_effect=requests.ConnectionError("offline")) as fetch:
            for _ in range(MAX_ATTEMPTS + 2):
                self.enrich()
        self.assertEqual(fetch.call_count, MAX_ATTEMPTS)

    def test_reachable_website_without_email_is_done(self) -> None:
        self.assertEqual(self.inspect({"": "nichts"}), ("ok", None, None))

    def test_only_valid_emails_are_returned(self) -> None:
        html = (
            '<a href="mailto:">x</a><a href="mailto:%20info@a.de?subject=x">y</a><a href="mailto:kein-email">z</a>'
            "name@beispiel.de logo@2x.png kontakt(at)salon(punkt)de"
        )
        emails = {item.email for item in extract_emails(html, "u")}
        self.assertEqual(emails, {"info@a.de", "kontakt@salon.de"})


class MailDnsTests(unittest.TestCase):
    def check(self, *answers: object) -> bool | None:
        accepts_mail.cache_clear()
        self.addCleanup(accepts_mail.cache_clear)
        with patch("scraper.enrichment.validation.dns.resolver.resolve", side_effect=answers):
            return accepts_mail("salon.de")

    def test_dns_answers(self) -> None:
        mx = lambda host: [type("MX", (), {"exchange": host})()]
        self.assertIs(self.check(mx("mail.salon.de.")), True)
        self.assertIs(self.check(mx(".")), False)
        self.assertIs(self.check(dns.resolver.NXDOMAIN()), False)
        self.assertIs(self.check(dns.resolver.NoAnswer(), ["1.2.3.4"]), True)
        self.assertIs(self.check(dns.resolver.NoAnswer(), dns.resolver.NoAnswer(), dns.resolver.NoAnswer()), False)
        self.assertIsNone(self.check(dns.resolver.LifetimeTimeout(timeout=4, errors=[])))


class CliTests(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        (self.base / "config" / "examples").mkdir(parents=True)
        for name, source in (("active.yaml", "friseursalons_de.yaml"), ("examples/juweliere_de.yaml", "juweliere_de.yaml")):
            (self.base / "config" / name).write_text((ROOT / "config" / "examples" / source).read_text(encoding="utf-8"), encoding="utf-8")
        previous = os.getcwd()
        os.chdir(self.base)
        self.addCleanup(os.chdir, previous)

    def cli(self, *argv: str, key: str = "k", answer: str = "nein") -> tuple[int, str]:
        output = io.StringIO()
        with patch("sys.argv", ["main.py", *argv]), patch("run.load_dotenv"), patch.dict(
            os.environ, {"PLACES_API_KEY": key}
        ), patch("builtins.input", return_value=answer), contextlib.redirect_stdout(output):
            code = run.main()
        return code, output.getvalue()

    def test_check_reports_missing_key_without_network(self) -> None:
        with patch(POST) as post:
            self.assertEqual(self.cli("check", key="")[0], 1)
            self.assertEqual(self.cli("check")[0], 0)
        post.assert_not_called()

    def test_check_online_sends_one_request(self) -> None:
        with patch(POST, return_value=Response(400, {"error": {"message": "API key not valid"}})) as post:
            code, output = self.cli("check", "--online")
        self.assertEqual((code, post.call_count), (1, 1))
        self.assertIn("API key not valid", output)

    def test_run_needs_confirmation(self) -> None:
        with patch(POST) as post:
            self.assertEqual(self.cli("run")[0], 1)
        post.assert_not_called()

    def test_run_respects_limit(self) -> None:
        with patch(POST, return_value=page("a", 3)) as post:
            code, output = self.cli("run", "--max-requests", "7", "--skip-email", answer="ja")
        self.assertEqual((code, post.call_count), (0, 7))
        self.assertIn("unvollstaendig", output)

    def test_test_run_uses_places_and_is_clearly_marked(self) -> None:
        path = Path("config/active.yaml")
        text = path.read_text(encoding="utf-8").replace("TESTLAUF: false", "TESTLAUF: true").replace("EMAILS_SUCHEN: true", "EMAILS_SUCHEN: false")
        path.write_text(text.replace("  - Berlin\n", "  - Brackwede\n"), encoding="utf-8")
        salon = Response(200, {"places": [in_city("1", "Bielefeld")]})
        salon.data["places"][0]["location"] = {"latitude": 50.1, "longitude": 8.1}
        area = city("Brackwede", "NRW", 50.0, district_of="Bielefeld")
        with patch(POST, side_effect=[area] + [salon] * 4) as post:
            code, output = self.cli("run", answer="ja")
        self.assertEqual((code, post.call_count), (0, 5), output)
        self.assertEqual(output.count("###  TESTLAUF"), 2)
        for expected in ("KOSTEN VOR DEM START", "5 bis hoechstens 20", "Brackwede (Ortsteil von Bielefeld", "TESTLAUF fertig"):
            self.assertIn(expected, output)
        self.assertTrue(Path("data/projects/friseursalons_de/test/final/alles_komplett.xlsx").exists())
        self.assertFalse(Path("data/projects/friseursalons_de/final").exists())
        self.assertIn("4 fertig", self.cli("status")[1])

    def test_test_run_never_exceeds_twenty_requests(self) -> None:
        self.use_cities("Berlin", TESTLAUF=True, EMAILS_SUCHEN=False, MAX_GOOGLE_ANFRAGEN=0)

        def answer(*_: object, **kwargs: dict) -> Response:
            if "locationRestriction" not in kwargs["json"]:
                return city("Berlin", "Berlin", 52.0)
            return page(f"{post.call_count}-", count=60)  # immer voll: wuerde ohne Limit weiter teilen

        with patch(POST, side_effect=answer) as post:
            self.cli("run", answer="ja")
        self.assertEqual(post.call_count, 20)

    def test_normal_run_has_no_test_marker(self) -> None:
        self.assertNotIn("###", self.cli("plan")[1])

    def test_project_selection(self) -> None:
        self.assertEqual(set(find_profiles()), {"friseursalons_de", "juweliere_de"})
        self.assertIn("juweliere_de", self.cli("projects")[1])
        self.assertIn("Juweliere DE", self.cli("plan", "--project", "juweliere_de")[1])
        code, output = self.cli("plan", "--project", "gibtsnicht")
        self.assertEqual(code, 1)
        self.assertIn("Vorhanden:", output)

    def test_export_without_data_fails_clearly(self) -> None:
        code, output = self.cli("export")
        self.assertEqual(code, 1)
        self.assertIn("Keine Rohdaten", output)
        self.assertFalse(Path("data/projects/friseursalons_de/final").exists())

    def use_cities(self, *cities: str, **extra: object) -> None:
        lines = ["PROJEKT_NAME: Städte Test", "SUCHBEGRIFFE: [Friseursalon]", "DE_WEIT: false", "GOOGLE_KATEGORIE: hair_salon"]
        lines += [f"ORTE: {json.dumps(cities)}", *(f"{key}: {json.dumps(value)}" for key, value in extra.items())]
        Path("config/active.yaml").write_text("\n".join(lines), encoding="utf-8")

    def test_city_run_searches_and_keeps_only_listed_cities(self) -> None:
        self.use_cities("Frankfurt", "Koeln", EMAILS_SUCHEN=False)
        found = Response(200, {"places": [in_city("1", "Frankfurt am Main"), in_city("2", "Offenbach am Main"), in_city("3", "Köln"), in_city("4", "")]})
        answers = [city("Frankfurt am Main", "Hessen", 50.0), city("Köln", "Nordrhein-Westfalen", 51.0), found, found]
        with patch(POST, side_effect=answers) as post:
            code, output = self.cli("run", answer="ja")
        self.assertEqual((code, post.call_count), (0, 4), output)
        self.assertEqual(post.call_args_list[2].kwargs["json"]["locationRestriction"]["rectangle"]["low"]["latitude"], 50.0)
        self.assertIn("2 komplett, 1 zu pruefen", output)
        sheet = load_workbook("data/projects/staedte_test/final/alles_komplett.xlsx").active
        column = [cell.value for cell in sheet[1]].index("ort") + 1
        self.assertEqual({sheet.cell(row, column).value for row in (2, 3)}, {"Frankfurt am Main", "Köln"})
        with patch(POST) as post:
            code, output = self.cli("run", answer="nein")
        self.assertEqual(code, 0)
        self.assertIn("keine Kosten", output)
        post.assert_not_called()

    def test_district_keeps_only_that_part_of_the_city(self) -> None:
        def salon(place_id: str, district: str, latitude: float) -> dict:
            item = in_city(place_id, "Bielefeld")
            item["location"] = {"latitude": latitude, "longitude": 8.1}
            if district:
                item["addressComponents"].append({"longText": district, "types": ["sublocality_level_1", "sublocality"]})
            return item

        self.use_cities("Brackwede", EMAILS_SUCHEN=False)
        found = [salon("1", "Brackwede", 50.1), salon("2", "", 50.1), salon("3", "Senne", 50.1), salon("4", "Mitte", 53.0), salon("5", "", 53.0)]
        area = city("Brackwede", "Nordrhein-Westfalen", 50.0, district_of="Bielefeld")
        with patch(POST, side_effect=[area, Response(200, {"places": found})]):
            code, output = self.cli("run", answer="ja")
        self.assertEqual(code, 0, output)
        self.assertIn("Brackwede (Ortsteil von Bielefeld, Nordrhein-Westfalen)", output)
        self.assertIn("2 komplett, 1 zu pruefen, 2 aussortiert", output)

    def test_ambiguous_district_asks_for_city(self) -> None:
        places = [city("Mitte", state, 50.0, district_of=name).data["places"][0] for name, state in (("Berlin", "Berlin"), ("Bielefeld", "NRW"))]
        with patch(POST, return_value=Response(200, {"places": places})):
            with self.assertRaisesRegex(ValueError, "mehrfach"):
                find_area(GooglePlacesClient("k"), "Mitte")
            for entry in ("Mitte, Bielefeld", "Bielefeld-Mitte"):
                self.assertEqual(find_area(GooglePlacesClient("k"), entry).stadt, "Bielefeld")

    def test_costs_are_shown_before_the_question(self) -> None:
        self.use_cities("Brackwede", MAX_GOOGLE_ANFRAGEN=100)
        with patch(POST) as post:
            code, output = self.cli("run", answer="nein")
        post.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("2 bis hoechstens 100", output)
        self.assertIn("0,07 $ bis hoechstens 3,50 $", output)

    def test_unknown_city_stops_before_search(self) -> None:
        self.use_cities("Hamburk")
        with patch(POST, return_value=city("Hamburg", "Hamburg", 53.0)) as post:
            code, output = self.cli("run", answer="ja")
        self.assertEqual((code, post.call_count), (1, 1))
        self.assertIn("'Hamburk'", output)

    def test_city_with_state_picks_the_right_place(self) -> None:
        both = Response(200, {"places": city("Neustadt", "Sachsen", 51.0).data["places"] + city("Neustadt", "Hessen", 50.0).data["places"]})
        with patch(POST, return_value=both):
            self.assertEqual(find_area(GooglePlacesClient("k"), "Neustadt, Hessen").south, 50.0)

    def test_plan_uses_config_without_network(self) -> None:
        self.use_cities("Berlin", "Hamburg", MAX_GOOGLE_ANFRAGEN=5)
        with patch(POST) as post:
            code, output = self.cli("plan")
            override = self.cli("plan", "--max-requests", "3")[1]
            longform = self.cli("--country", "germany", "--full-run")[0]
        post.assert_not_called()
        self.assertEqual((code, longform), (0, 1))
        self.assertIn("2 Orte (Berlin; Hamburg)", output)
        self.assertIn("4 bis hoechstens 5", output)
        self.assertIn("Noetig sind mindestens 4", override)

    def test_invalid_simple_config_is_explained(self) -> None:
        for lines, message in (
            ("DE_WEIT: false\nORTE: []", "ORTE ist leer"),
            ("DE_WEIT: vielleicht", "true oder false"),
            ("DE_WEIT: true\nSTADT: [Berlin]", "Unbekannte Einstellung: STADT"),
            ("DE_WEIT: true\nMAX_GOOGLE_ANFRAGEN: viele", "ganze Zahl"),
        ):
            Path("config/active.yaml").write_text("PROJEKT_NAME: A\nSUCHBEGRIFFE: [B]\n" + lines, encoding="utf-8")
            code, output = self.cli("plan")
            self.assertEqual(code, 1)
            self.assertIn(message, output)

    def test_germany_wide_ignores_cities(self) -> None:
        self.assertEqual(ACTIVE.areas, [])
        self.assertEqual(ACTIVE.slug, "friseursalons_de")

    def test_shipped_active_config_is_valid(self) -> None:
        config = load_config(ROOT / "config" / "active.yaml")
        self.assertTrue(config.search_terms)

    def test_changed_category_is_searched_again(self) -> None:
        with patch(POST, return_value=page("a", 1)) as post:
            for category in ("hair_salon", "hair_salon", "barber_shop"):
                discover_google_places(
                    ["X"], [BERLIN], "raw", "cp.jsonl", included_type=category, client=GooglePlacesClient("k")
                )
        self.assertEqual(post.call_count, 2)


if __name__ == "__main__":
    unittest.main()
