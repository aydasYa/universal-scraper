from __future__ import annotations

from functools import lru_cache
from urllib.parse import urlparse

import dns.exception
import dns.resolver

EMAIL_OK = "ok"
EMAIL_UNSURE = "unsicher"
EMAIL_INVALID = "ungueltig"

SITE_OK = "ok"
SITE_UNREACHABLE = "nicht_erreichbar"
SITE_SOCIAL = "social_media"
SITE_PORTAL = "portal"
SITE_PARKED = "geparkt"
SITE_UNCHECKED = "nicht_geprueft"
SITE_MISSING = "keine_website"

FREEMAIL_DOMAINS = {
    "aol.com", "aol.de", "arcor.de", "freenet.de", "gmail.com", "gmx.de", "gmx.net", "googlemail.com",
    "hotmail.com", "hotmail.de", "icloud.com", "live.de", "mail.de", "me.com", "online.de", "outlook.com",
    "outlook.de", "posteo.de", "t-online.de", "web.de", "yahoo.com", "yahoo.de",
}
SOCIAL_DOMAINS = {
    "facebook.com", "fb.com", "fb.me", "instagram.com", "linkedin.com", "linktr.ee", "pinterest.com",
    "pinterest.de", "tiktok.com", "twitter.com", "wa.me", "whatsapp.com", "x.com", "youtube.com",
}
PORTAL_DOMAINS = {
    "booksy.com", "dasoertliche.de", "gelbeseiten.de", "planity.com", "salonkee.de", "treatwell.de", "yelp.com", "yelp.de",
}
PARKING_DOMAINS = {
    "above.com", "afternic.com", "bodis.com", "dan.com", "hugedomains.com", "parkingcrew.net", "sedo.com", "sedoparking.com",
}
PARKING_PHRASES = (
    "domain steht zum verkauf",
    "domain ist zu verkaufen",
    "domain zu verkaufen",
    "domain ist geparkt",
    "domain wurde geparkt",
    "domain is for sale",
    "domain may be for sale",
    "buy this domain",
    "this domain is parked",
)


def base_domain(value: str) -> str:
    """Hauptdomain einer URL oder eines Hostnamens: "https://www.salon.de/x" -> "salon.de"."""
    host = urlparse(value if "://" in value else f"//{value}").hostname or ""
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        pass
    return ".".join(host.lower().strip(".").split(".")[-2:])


def special_site_status(url: str) -> str:
    """Status fuer Adressen, die keine eigene Website des Betriebs sind, sonst leer."""
    domain = base_domain(url)
    if domain in SOCIAL_DOMAINS:
        return SITE_SOCIAL
    if domain in PORTAL_DOMAINS:
        return SITE_PORTAL
    return SITE_PARKED if domain in PARKING_DOMAINS else ""


def looks_parked(text: str) -> bool:
    normalized = " ".join(text.lower().split())
    # Verkaufsseiten sind kurz; laengere Seiten koennen den Satz zufaellig enthalten.
    return len(normalized) < 3000 and any(phrase in normalized for phrase in PARKING_PHRASES)


@lru_cache(maxsize=None)
def accepts_mail(domain: str) -> bool | None:
    """True/False laut DNS, None wenn DNS keine klare Antwort gibt."""
    try:
        name = domain.encode("idna").decode("ascii")
    except UnicodeError:
        return False
    try:
        answers = dns.resolver.resolve(name, "MX", lifetime=4)
        return any(str(item.exchange) != "." for item in answers)  # "." heisst: nimmt keine Mails an
    except dns.resolver.NXDOMAIN:
        return False
    except dns.resolver.NoAnswer:
        pass
    except (dns.exception.DNSException, OSError):
        return None
    # Ohne MX-Eintrag gilt laut Mail-Standard die Adresse der Domain selbst.
    for kind in ("A", "AAAA"):
        try:
            dns.resolver.resolve(name, kind, lifetime=4)
            return True
        except dns.resolver.NoAnswer:
            continue
        except dns.resolver.NXDOMAIN:
            return False
        except (dns.exception.DNSException, OSError):
            return None
    return False
