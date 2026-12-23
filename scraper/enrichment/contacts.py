from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from scraper.enrichment.validation import (
    EMAIL_INVALID,
    EMAIL_OK,
    EMAIL_UNSURE,
    FREEMAIL_DOMAINS,
    SITE_MISSING,
    SITE_OK,
    SITE_PARKED,
    SITE_UNCHECKED,
    SITE_UNREACHABLE,
    accepts_mail,
    base_domain,
    looks_parked,
    special_site_status,
)
from scraper.matching.normalize import normalize_url
from scraper.models import PlaceRecord
from scraper.storage import append_jsonl

LOGGER = logging.getLogger(__name__)
EMAIL_RE = re.compile(r"(?<![\w.+-])([A-Z0-9._%+-]+@[A-ZÄÖÜß0-9.-]+\.[A-Z]{2,})(?![\w.+-])", re.I)
PREFERRED_PREFIXES = ("info@", "kontakt@", "office@", "hallo@", "hello@", "termin@", "service@")
LOW_PRIORITY_PREFIXES = ("datenschutz@", "privacy@", "presse@", "bewerbung@")
CONTACT_PATHS = ["", "impressum", "kontakt", "ueber-uns", "about", "contact"]
CONTACT_LINK_RE = re.compile(r"impressum|imprint|kontakt|contact", re.I)
MAX_CONTACT_LINKS = 4
FOREIGN_CONFIDENCE = 0.3
DEFAULT_TIMEOUT_SECONDS = 5
MAX_ATTEMPTS = 3
AT_RE = re.compile(r"\s*[\(\[]\s*at\s*[\)\]]\s*", re.I)
DOT_RE = re.compile(r"\s*[\(\[]\s*(?:dot|punkt)\s*[\)\]]\s*", re.I)
PLACEHOLDER_DOMAINS = {"example.com", "example.org", "example.de", "beispiel.de", "domain.de", "domain.com"}
FILE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")


class ContactFetchError(RuntimeError):
    """Website war nicht abrufbar; das ist etwas anderes als "keine E-Mail gefunden"."""


@dataclass(frozen=True)
class EmailCandidate:
    email: str
    source_url: str
    confidence: float
    email_type: str
    email_status: str = EMAIL_OK


@dataclass(frozen=True)
class Page:
    html: str
    url: str  # Adresse nach Weiterleitungen


@dataclass(frozen=True)
class WebsiteResult:
    status: str
    candidate: EmailCandidate | None = None


class ContactCheckpointStore:
    def __init__(self, path: str | Path = "data/checkpoints/contact_enrichment.jsonl"):
        self.path = Path(path)
        self.records: dict[str, dict] = {}
        if self.path.exists():
            with self.path.open("r", encoding="utf-8") as handle:
                for line_number, line in enumerate(handle, start=1):
                    if not line.strip():
                        continue
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError as exc:
                        LOGGER.warning(
                            "skipping invalid contact checkpoint line file=%s line=%s error=%s",
                            self.path,
                            line_number,
                            exc,
                        )
                        continue
                    website = self._key(record.get("website", ""))
                    if website:
                        self.records[website] = record

    @staticmethod
    def _key(website: str) -> str:
        return normalize_url(website)

    def get_done(self, website: str) -> dict | None:
        record = self.records.get(self._key(website))
        # Eintraege ohne website_status stammen aus der Zeit vor der Pruefung und werden einmal wiederholt.
        if record and record.get("website_status") and (record.get("status") == "done" or record.get("attempts", 0) >= MAX_ATTEMPTS):
            return record
        return None

    def get_checked(self, website: str) -> dict | None:
        """Letztes Ergebnis, auch wenn die Website nicht erreichbar war."""
        record = self.records.get(self._key(website))
        return record if record and record.get("website_status") else None

    def attempts(self, website: str) -> int:
        return int((self.records.get(self._key(website)) or {}).get("attempts", 0))

    def write(self, website: str, result: WebsiteResult, status: str, **extra: object) -> None:
        normalized_website = self._key(website)
        candidate = result.candidate
        record = {
            "website": normalized_website,
            "status": status,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "email": candidate.email if candidate else "",
            "source_url": candidate.source_url if candidate else "",
            "confidence": candidate.confidence if candidate else None,
            "email_type": candidate.email_type if candidate else "",
            "email_status": candidate.email_status if candidate else "",
            "website_status": result.status,
            **extra,
        }
        self.records[normalized_website] = record
        append_jsonl(self.path, record)


def _fetch(url: str, timeout: int = DEFAULT_TIMEOUT_SECONDS, session: requests.Session | None = None) -> Page:
    requester = session or requests
    response = requester.get(url, timeout=timeout, headers={"User-Agent": "StandortScraper/1.0"})
    response.raise_for_status()
    content_type = response.headers.get("content-type", "")
    if "text/html" not in content_type and "text/plain" not in content_type:
        return Page("", response.url)
    return Page(response.text, response.url)


def _candidate_score(email: str) -> tuple[float, str]:
    lower = email.lower()
    if lower.startswith(PREFERRED_PREFIXES):
        return 0.9, "allgemein"
    if lower.startswith(LOW_PRIORITY_PREFIXES):
        return 0.35, "niedrig_priorisiert"
    return 0.65, "unklar"


def _clean_email(value: str) -> str:
    email = unquote(value).strip().strip(".").lower()
    if not EMAIL_RE.fullmatch(email) or email.endswith(FILE_SUFFIXES):
        return ""
    return "" if email.rsplit("@", 1)[1] in PLACEHOLDER_DOMAINS else email


def extract_emails(html: str, source_url: str) -> list[EmailCandidate]:
    soup = BeautifulSoup(html, "html.parser")
    text = DOT_RE.sub(".", AT_RE.sub("@", soup.get_text(" ")))
    mailtos = [link.get("href", "")[7:].split("?", 1)[0] for link in soup.select('a[href^="mailto:"]')]
    emails = set(mailtos)
    emails.update(match.group(1) for match in EMAIL_RE.finditer(text))
    candidates: list[EmailCandidate] = []
    for normalized in sorted({_clean_email(email) for email in emails}):
        if not normalized:
            continue
        confidence, email_type = _candidate_score(normalized)
        candidates.append(EmailCandidate(normalized, source_url, confidence, email_type))
    return sorted(candidates, key=lambda item: item.confidence, reverse=True)


def _contact_urls(website: str) -> list[str]:
    url = website.strip()
    if not re.match(r"^https?://", url, flags=re.I):
        url = "https://" + url
    parsed = urlparse(url)
    if not parsed.netloc:
        return []
    # Zuerst die Original-URL: Manche Websites sind nur mit "www." oder Unterpfad erreichbar.
    root = f"{parsed.scheme}://{parsed.netloc}/"
    original = url.split("#", 1)[0] if parsed.path else root
    return list(dict.fromkeys([original, *(root + path for path in CONTACT_PATHS)]))


def _contact_links(page: Page) -> list[str]:
    """Links der Seite, die nach Impressum oder Kontakt aussehen, z.B. /impressum.html."""
    links = []
    for link in BeautifulSoup(page.html, "html.parser").select("a[href]"):
        try:
            url = urljoin(page.url, link["href"]).split("#", 1)[0]
            same_site = url.startswith(("http://", "https://")) and base_domain(url) == base_domain(page.url)
        except ValueError:
            continue
        if same_site and CONTACT_LINK_RE.search(f"{urlparse(url).path} {link.get_text(' ')}"):
            links.append(url)
    return list(dict.fromkeys(links))[:MAX_CONTACT_LINKS]


def _best_candidate(candidates: list[EmailCandidate], own_domains: set[str]) -> EmailCandidate | None:
    """Eigene Domain vor Freemail vor fremder Domain; Adressen ohne Mailempfang nur als letzte Wahl."""
    ranked = []
    for candidate in candidates:
        domain = candidate.email.rsplit("@", 1)[1]
        own = base_domain(domain) in own_domains
        foreign = not own and domain not in FREEMAIL_DOMAINS
        if foreign:
            candidate = replace(candidate, confidence=min(candidate.confidence, FOREIGN_CONFIDENCE))
        ranked.append((candidate, own, foreign))
    ranked.sort(key=lambda item: (item[0].confidence, item[1]), reverse=True)
    for candidate, _, foreign in ranked:
        deliverable = accepts_mail(candidate.email.rsplit("@", 1)[1])
        if deliverable is not False:
            unsure = foreign or deliverable is None
            return replace(candidate, email_status=EMAIL_UNSURE if unsure else EMAIL_OK)
    return replace(ranked[0][0], email_status=EMAIL_INVALID) if ranked else None


def inspect_website(website: str, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> WebsiteResult:
    """Prueft die Website und sucht die passendste E-Mail-Adresse."""
    if status := special_site_status(website):
        return WebsiteResult(status)
    own_domains = {base_domain(website)}
    candidates: dict[str, EmailCandidate] = {}
    best: EmailCandidate | None = None
    reached = False
    last_error: Exception | None = None
    queue = _contact_urls(website)
    seen: set[str] = set()
    with requests.Session() as session:
        while queue:
            url = queue.pop(0)
            if url.rstrip("/") in seen:
                continue
            seen.add(url.rstrip("/"))
            try:
                page = _fetch(url, timeout=timeout, session=session)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_error = exc
                if not reached:
                    break  # Server nicht erreichbar: weitere Unterseiten kosten nur Zeit.
                continue
            except Exception as exc:
                LOGGER.debug("contact fetch failed url=%s error=%s", url, exc)
                last_error = exc
                continue
            seen.add(page.url.rstrip("/"))
            if not reached:
                reached = True
                if status := special_site_status(page.url):
                    return WebsiteResult(status)
                if looks_parked(BeautifulSoup(page.html, "html.parser").get_text(" ")):
                    return WebsiteResult(SITE_PARKED)
                own_domains.add(base_domain(page.url))
                queue = _contact_links(page) + queue
            for candidate in extract_emails(page.html, page.url):
                candidates.setdefault(candidate.email, candidate)
            best = _best_candidate(list(candidates.values()), own_domains)
            if best and best.email_status == EMAIL_OK and best.email_type == "allgemein":
                break  # Besser wird es nicht: allgemeine Adresse, passende Domain, Mailempfang moeglich.
    if not reached:
        raise ContactFetchError(str(last_error or "ungueltige Adresse")) from last_error
    return WebsiteResult(SITE_OK, best)


def _apply_checkpoint(record: PlaceRecord, cached: dict) -> None:
    record.website_status = cached.get("website_status", "")
    if cached.get("email"):
        record.email = cached["email"]
        record.email_status = cached.get("email_status", "")
        record.email_quelle_url = cached.get("source_url", "")
        record.email_typ = cached.get("email_type", "")
        record.email_confidence = cached.get("confidence")


def _apply_result(record: PlaceRecord, result: WebsiteResult) -> None:
    record.website_status = result.status
    candidate = result.candidate
    if not candidate:
        return
    record.email = candidate.email
    record.email_status = candidate.email_status
    record.email_quelle_url = candidate.source_url
    record.email_typ = candidate.email_type
    record.email_confidence = candidate.confidence


def enrich_contacts(
    records: list[PlaceRecord],
    checkpoint_path: str | Path = "data/checkpoints/contact_enrichment.jsonl",
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    max_workers: int = 4,
    fetch_missing: bool = True,
) -> None:
    """fetch_missing=False uebernimmt nur gespeicherte Ergebnisse, ohne Websites abzurufen."""
    checkpoints = ContactCheckpointStore(checkpoint_path)
    pending: dict[str, list[tuple[int, PlaceRecord]]] = defaultdict(list)
    for index, record in enumerate(records, start=1):
        record.website_status = SITE_UNCHECKED if record.website else SITE_MISSING
        if not record.website or record.email:
            continue
        website = normalize_url(record.website)
        if not website:
            continue
        cached = checkpoints.get_done(website) if fetch_missing else checkpoints.get_checked(website)
        if cached:
            _apply_checkpoint(record, cached)
            LOGGER.info(
                "contact checkpoint skip %s/%s website=%s email=%s",
                index,
                len(records),
                website,
                "yes" if cached.get("email") else "no",
            )
            continue
        pending[website].append((index, record))

    if not pending or not fetch_missing:
        return

    max_workers = max(1, min(max_workers, len(pending)))
    pending_records = sum(len(group) for group in pending.values())
    LOGGER.info(
        "contact enrichment pending websites=%s records=%s workers=%s timeout=%ss",
        len(pending),
        pending_records,
        max_workers,
        timeout,
    )

    def finish_website(done_count: int, website: str, result: WebsiteResult) -> None:
        for _, record in pending[website]:
            _apply_result(record, result)
        checkpoints.write(website, result, "done")
        LOGGER.info(
            "contact checkpoint done website=%s/%s records=%s url=%s website_status=%s email=%s",
            done_count,
            len(pending),
            len(pending[website]),
            website,
            result.status,
            f"{result.candidate.email} ({result.candidate.email_status})" if result.candidate else "none",
        )

    executor = ThreadPoolExecutor(max_workers=max_workers)
    try:
        future_to_website = {
            executor.submit(inspect_website, group[0][1].website, timeout=timeout): website
            for website, group in pending.items()
        }
        for done_count, future in enumerate(as_completed(future_to_website), start=1):
            website = future_to_website[future]
            try:
                result = future.result()
            except Exception as exc:
                LOGGER.warning("contact enrichment failed url=%s error=%s", website, exc)
                failed = WebsiteResult(SITE_UNREACHABLE)
                for _, record in pending[website]:
                    _apply_result(record, failed)
                checkpoints.write(website, failed, "error", error=str(exc), attempts=checkpoints.attempts(website) + 1)
                continue
            finish_website(done_count, website, result)
    except KeyboardInterrupt:
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    else:
        executor.shutdown(wait=True)
