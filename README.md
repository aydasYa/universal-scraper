# Universeller Standort-Scraper

Robuste Pipeline fuer physische lokale Unternehmensstandorte in Deutschland. Discovery erfolgt aktuell ueber Google Places API (New), die Branche wird aber nicht mehr hart im Code festgelegt.

Das aktive Suchprofil steht in [config/active.yaml](config/active.yaml). Dort stellst du ein, ob du z.B. Friseursalons, Juweliere oder spaeter eine andere Zielgruppe suchen willst.

Beispiele liegen unter:

- [config/examples/friseursalons_de.yaml](config/examples/friseursalons_de.yaml)
- [config/examples/juweliere_de.yaml](config/examples/juweliere_de.yaml)

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

In `.env` muss `PLACES_API_KEY` gesetzt werden. Secrets gehoeren nicht ins Repository.

## Pipeline

1. Places API (New) Text Search mit Deutschland-Raster, Pagination, FieldMask und Kachelsplitting
2. Keyword-Provenienz pro Google Place ID zusammenfuehren
3. Standorte konservativ deduplizieren
4. Relevanz anhand des aktiven Suchprofils bewerten
5. Websites aus Google Places pruefen, nach E-Mail-Adressen durchsuchen und diese bewerten
6. Final klassifizieren
7. Drei getrennte XLSX-Dateien exportieren

Rohdaten liegen standardmaessig unter `data/projects/<slug>/raw/google_places/`. Der `<slug>` kommt aus `config/active.yaml`.

Beispiel:

```text
project.slug: friseursalons_de
```

ergibt:

```text
data/projects/friseursalons_de/raw/google_places/
data/projects/friseursalons_de/final/
data/projects/friseursalons_de/reports/
data/projects/friseursalons_de/checkpoints/
```

Aenderungen an Deduping, Klassifizierung oder XLSX-Export koennen aus vorhandenen Rohdaten erneut verarbeitet werden, ohne Google erneut abzufragen.

## Config einstellen

Alles ausser dem API-Key steht in [config/active.yaml](config/active.yaml):

| Einstellung | Bedeutung |
|---|---|
| `PROJEKT_NAME` | Name und Ergebnisordner, z.B. `Juweliere DE` -> `data/projects/juweliere_de/` |
| `SUCHBEGRIFFE` | jeder Begriff wird einzeln bei Google gesucht |
| `DE_WEIT` | `true` = ganz Deutschland, `false` = nur `ORTE` |
| `ORTE` | Stadt, Gemeinde oder Ortsteil wie `Brackwede`; bei haeufigen Namen genauer: `Mitte, Berlin` |
| `TESTLAUF` | `true` = Probelauf nur mit `ORTE`, hoechstens 20 Anfragen |
| `GOOGLE_KATEGORIE` | Google-Typ wie `hair_salon`, darf leer sein |
| `PASST`, `UNSICHER`, `PASST_NICHT` | optional: Begriffe, die Treffer auf die drei Excel-Dateien verteilen |
| `MAX_GOOGLE_ANFRAGEN` | Limit pro Lauf, `0` = kein Limit |
| `EMAILS_SUCHEN` | Websites nach E-Mails durchsuchen |

Vorlagen liegen unter `config/examples/`. Optionen im Terminal wie `--max-requests` haben Vorrang vor der Config.
Das alte Format mit `project:` und `search:` funktioniert weiter.

Vor jedem Lauf zeigt das Programm Anfragen und Kosten als Spanne; `run` startet erst nach `ja`.

Bei der Ortssuche fragt das Programm jeden neuen Ort einmal bei Google ab und merkt sich ihn. Findet es einen Ort
nicht, stoppt es vor der Suche. Treffer aus anderen Orten landen in `aussortiert.xlsx`, unklare in der
manuellen Pruefung. Nennt Google keinen Ortsteil, entscheidet die Lage im rechteckigen Kartenausschnitt; am Rand
koennen deshalb einzelne Treffer aus dem Nachbarortsteil dabei sein.

## Befehle

| Befehl | Zweck | Google-Anfragen |
|---|---|---|
| `python main.py check` | Config, API-Key und vorhandene Daten pruefen | keine (mit `--online` eine) |
| `python main.py projects` | alle Suchprofile anzeigen | keine |
| `python main.py plan` | Suche aus der Config und Kosten schaetzen | keine |
| `python main.py run` | Suche aus der Config, fragt vor dem Start nach | bis `MAX_GOOGLE_ANFRAGEN` |
| `python main.py status` | Fortschritt, Fehler, Trefferzahlen | keine |
| `python main.py export` | Rohdaten zu Excel, bereits gefundene E-Mails werden uebernommen | keine |
| `python main.py enrich` | Rohdaten zu Excel, mit E-Mail-Suche | keine |

`python main.py commands` zeigt dieselbe Uebersicht im Terminal.

Empfohlene Reihenfolge: `check`, `plan`, `run`.

### Suchprofil pro Befehl waehlen

```bash
python main.py plan --project juweliere_de
```

`--project` sucht den Slug in `config/` und `config/examples/`. Ohne `--project` gilt `config/active.yaml`.

### Limit fuer Google-Anfragen

Jeder Lauf stoppt bei `MAX_GOOGLE_ANFRAGEN` (ohne Angabe nach 1000), der Testlauf nach 20. Wiederholungen nach Fehlern zaehlen mit.
Das gilt auch fuer die Langform `--country germany --full-run`.

```bash
python main.py run --max-requests 500
```

`--max-requests 0` schaltet das Limit aus. Ist es erreicht, wird aus den bisherigen Daten Excel erzeugt; ein erneuter
`run` setzt fort. Das Limit gilt pro Lauf, das Google-Freikontingent dagegen pro Monat.

### Testlauf

Trage unter `ORTE` einen Zielort ein und stelle `TESTLAUF: true`. Danach normal `plan` und `run` nutzen. Es laeuft alles
wie sonst, aber mit deutlichem Hinweis `TESTLAUF`, hoechstens 20 Google-Anfragen und eigenen Daten unter
`data/projects/<slug>/test/`. Auch bei `DE_WEIT: true` wird dann nur in `ORTE` gesucht.

### Verhalten bei Fehlern

- Falscher Key oder ungueltige Anfrage: sofortiger Stopp mit der Meldung von Google.
- Fuenf fehlgeschlagene Suchen in Folge: Stopp.
- Fehler auf einer Folgeseite: bereits geladene Treffer bleiben, die Kachel wird beim naechsten Lauf wiederholt.
- Keine Rohdaten: Es wird nichts geschrieben, vorhandene Excel-Dateien bleiben erhalten.

### Bewertung

Der Suchbegriff, ueber den ein Ort gefunden wurde, zaehlt nicht als Beleg fuer die Branche. Entscheidend sind Name und
Google-Typen; der Google-Haupttyp zaehlt am staerksten. Standorte ausserhalb Deutschlands werden aussortiert.
Setze deshalb fuer neue Branchen `GOOGLE_KATEGORIE`.

### Experimentell: feste Gebietsgrenze

`--strict-area` laesst Google nur Treffer innerhalb der Kachel liefern. Das kann doppelte Treffer sparen, wurde aber
noch nicht mit echten Daten verglichen. Deshalb ist es standardmaessig aus.

### Smart-Split gegen Rohduplikate

Bei sehr dichten Regionen wie Berlin kann Google in vielen Unterkacheln fast dieselben Standorte zurueckgeben. Deshalb ist `Smart-Split` standardmaessig aktiv.

Eine dichte Unterkachel wird nur weiter geteilt, wenn sie fuer denselben Suchbegriff genug neue Google Place IDs bringt.

Standard:

```bash
--split-min-new-place-ids 8 --split-min-new-ratio 0.15
```

Das bedeutet: Eine Unterkachel wird weiter geteilt, wenn sie mindestens 8 neue Place IDs oder mindestens 15 Prozent neue Place IDs liefert.

Maximale, alte Suchbreite erzwingen:

```bash
python main.py --country germany --full-run --resume --no-smart-split
```

Das kann mehr Treffer in Grenzfaellen finden, erzeugt aber deutlich mehr Rohduplikate und API-Aufrufe.

## Resume und Checkpoints

Google-Checkpoints werden unter `data/projects/<slug>/checkpoints/google_places.jsonl` gespeichert. Der Schluessel besteht aus `keyword + tile`. Mit `--resume` werden erfolgreiche Keyword/Kachel-Kombinationen uebersprungen.

Contact-Checkpoints werden unter `data/projects/<slug>/checkpoints/contact_enrichment.jsonl` gespeichert. Bereits gepruefte Websites werden beim naechsten Lauf wiederverwendet, auch wenn keine E-Mail gefunden wurde. Nicht erreichbare Websites werden in spaeteren Laeufen erneut versucht, insgesamt hoechstens dreimal.

Abbruchverhalten:

- `Ctrl-C` beendet die CLI ohne langen Python-Traceback.
- Fertige Google-Kacheln und fertig gepruefte Websites bleiben durch Checkpoints erhalten.
- Wenn beim Resume eine fertige Google-Kachel mit Unterteilung uebersprungen wird, werden ihre Unterkacheln wieder in die Warteschlange gelegt.
- Rohdaten, verarbeitete JSONL-Dateien und XLSX-Exports werden atomar geschrieben. Ein Abbruch ersetzt finale Dateien erst, wenn die neue Datei vollstaendig geschrieben wurde.
- Beschadigte Restzeilen in JSONL-Dateien aus alten Abbruechen werden beim Lesen uebersprungen und als Warnung geloggt.

## Outputs

Der Hauptoutput besteht aus drei getrennten Dateien:

- `data/projects/<slug>/final/alles_komplett.xlsx`: akzeptierte relevante Standorte
- `data/projects/<slug>/final/manuelle_pruefung.xlsx`: unsichere Branchen- oder Dedup-Faelle
- `data/projects/<slug>/final/aussortiert.xlsx`: klare irrelevante, geschlossene oder verworfene Duplikate

Zusaetzlich entsteht `data/projects/<slug>/reports/keyword_statistik.xlsx` mit Recall-Statistik je Suchbegriff. Die Datei enthaelt neben der Gesamtzahl `auch_ueber_andere_keywords` auch:

- `auch_ueber_andere_keywords_details`: andere Keywords mit Anzahl, z.B. `Barbershop: 120; Damenfriseur: 40`
- `keyword_kombinationen_details`: Kombinationen der Suchbegriffe mit Anzahl
- `auch_kw_*`: numerische Ueberschneidungen je aktivem Suchbegriff

## Keyword-Provenienz

Jeder Standort behaelt `erstfund_keyword`, `gefunden_durch_suchbegriffe`, `anzahl_suchbegriffe` und automatische Boolean-Spalten fuer alle Suchbegriffe.

Beispiel Friseursalons:

```text
kw_herrenfriseur
kw_barbershop
kw_damenfriseur
kw_friseursalon
```

Beispiel Juweliere:

```text
kw_juwelier
kw_goldschmied
kw_schmuckgeschaeft
```

## Deduplizierung

Eine Zeile entspricht einem physischen Standort. Gleiche Google Place ID wird automatisch zusammengefuehrt. Weitere automatische Merges erfolgen nur bei starken Kombinationen aus Adresse, Name, Telefon oder Koordinaten. Gleiche Website-Domain allein ist niemals ein Duplikat-Signal; Kettenstandorte bleiben getrennt.

## Kontakt-Enrichment

Wenn Google Places eine Website liefert, werden Startseite und typische Kontakt-/Impressumsseiten per HTTP durchsucht. Erkannt werden `mailto:` und sichtbare E-Mail-Adressen. Fehlende E-Mail disqualifiziert keinen Standort.

Stehen mehrere Adressen auf der Website, gilt: eigene Domain vor Freemail (z.B. gmx.de) vor fremder Domain. Reicht die Startseite nicht, werden auch verlinkte Kontakt- und Impressumsseiten geprueft.

| `email_status` | Bedeutung |
|---|---|
| `ok` | Domain nimmt laut DNS Mails an und passt zur Website oder ist ein Freemail-Anbieter |
| `unsicher` | fremde Domain (z.B. Webagentur) oder DNS gab keine klare Antwort |
| `ungueltig` | Domain existiert nicht oder nimmt keine Mails an |

| `website_status` | Bedeutung |
|---|---|
| `ok` | Website erreichbar |
| `nicht_erreichbar` | kein Abruf moeglich; manche Websites blockieren auch automatische Zugriffe |
| `social_media` | z.B. Facebook oder Instagram, keine eigene Website |
| `portal` | Buchungs- oder Branchenportal, z.B. Treatwell |
| `geparkt` | Domain steht zum Verkauf |
| `nicht_geprueft` | noch kein Lauf mit E-Mail-Suche |
| `keine_website` | Google nennt keine Website |

Ob ein einzelnes Postfach existiert, wird nicht geprueft: Das ist ohne Testmail nicht sicher feststellbar. Checkpoints aus aelteren Versionen ohne diese Angaben werden bei der naechsten E-Mail-Suche einmal neu geprueft.

Der Fortschritt wird unter `data/projects/<slug>/checkpoints/contact_enrichment.jsonl` gecached. Ein Abbruch waehrend des E-Mail-Crawlings verliert dadurch beim naechsten Lauf nicht mehr alle bereits geprueften Websites. Langsame Websites werden mit kurzem Timeout uebersprungen.

Steuerbare Optionen:

```bash
python main.py enrich --contact-timeout 5 --contact-workers 4
```

Terminalmeldungen:

```text
INFO contact enrichment pending websites=1114 records=1114 workers=4 timeout=5s
INFO contact checkpoint done website=1/1114 records=1 url=https://www.example.de website_status=ok email=info@example.de (ok)
INFO contact checkpoint skip 1605/1759 website=https://www.example.de email=yes
```

## Tests

```bash
python -m unittest discover
```

Die Tests nutzen Fixtures und starten keine echte Google-API-Suche.
