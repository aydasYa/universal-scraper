# Anleitung: Universal Scraper

Das Programm sucht Betriebe einer Branche über Google Places, sucht auf deren Websites nach E-Mail-Adressen und speichert alles als Excel.

**Kurzfassung:** Config einstellen → `plan` → `run` → Excel öffnen.

## 1. Einmalig einrichten

Du brauchst Python 3.9 oder neuer und einen Google-API-Key.

Projekt holen und in den Ordner wechseln:

```bash
git clone git@github.com:aydasYa/universal-scraper.git
```

```bash
cd universal-scraper
```

Umgebung anlegen, aktivieren und Pakete installieren:

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install -r requirements.txt
```

### Google-Key eintragen

1. In der [Google Cloud Console](https://console.cloud.google.com/) ein Projekt mit aktivierter Abrechnung auswählen.
2. Unter „APIs & Dienste“ die **Places API (New)** aktivieren.
3. Unter „Anmeldedaten“ einen API-Key erstellen.
4. Die Key-Datei anlegen und öffnen (macOS):

```bash
cp -n .env.example .env; open -e .env
```

5. Den Key ohne Leerzeichen hinter `PLACES_API_KEY=` einfügen und speichern.

Den Key nie weitergeben. Die Datei `.env` wird nicht zu GitHub hochgeladen.

### Prüfen, ob alles bereit ist

```bash
python main.py check --online
```

Am Ende muss `Bereit fuer Google-Abfragen.` stehen. Der Hinweis `Noch keine Rohdaten` ist vor dem ersten Lauf normal.

## 2. Bei jedem Start

Terminal im Projektordner öffnen und die Umgebung aktivieren:

```bash
source .venv/bin/activate
```

Vorne in der Zeile steht dann `(.venv)`.

## 3. Suche einstellen

Alle Einstellungen stehen in `config/active.yaml`:

```bash
open -e config/active.yaml
```

| Einstellung | Was du einträgst |
|---|---|
| `PROJEKT_NAME` | Name der Suche. Jeder Name bekommt einen eigenen Ergebnisordner. |
| `SUCHBEGRIFFE` | Wonach gesucht wird, z. B. `Friseursalon`. Jeder Begriff kostet eigene Anfragen. |
| `DE_WEIT` | `true` = ganz Deutschland, `false` = nur die Orte unter `ORTE` |
| `ORTE` | Städte oder Ortsteile, z. B. `Berlin` oder `Brackwede, Bielefeld` |
| `TESTLAUF` | `true` = kleiner Test mit höchstens 20 Anfragen, `false` = normaler Lauf |
| `MAX_GOOGLE_ANFRAGEN` | Danach stoppt der Lauf. `0` bedeutet kein Limit, also Vorsicht. |
| `EMAILS_SUCHEN` | `true` = Websites nach E-Mails durchsuchen |
| `GOOGLE_KATEGORIE` | Google-Typ der Branche, z. B. `hair_salon`. Darf leer bleiben. |

Beispiel für einen Test:

```yaml
PROJEKT_NAME: Friseure Bielefeld

SUCHBEGRIFFE:
  - Friseursalon
  - Barbershop

DE_WEIT: false

ORTE:
  - Brackwede, Bielefeld

TESTLAUF: true
MAX_GOOGLE_ANFRAGEN: 200
EMAILS_SUCHEN: true
GOOGLE_KATEGORIE: hair_salon
```

Die zwei Leerzeichen vor jedem `-` müssen bleiben. Speichern nicht vergessen.

**Andere Branche:** `PROJEKT_NAME`, `SUCHBEGRIFFE` und `GOOGLE_KATEGORIE` ändern. Falls `PASST`, `UNSICHER` oder `PASST_NICHT` ausgefüllt sind, diese Listen ebenfalls anpassen. Vorlagen liegen in `config/examples/`.

## 4. Suche starten

Zuerst die kostenlose Vorschau mit Ort, Suchbegriffen und Kosten:

```bash
python main.py plan
```

Wenn alles stimmt:

```bash
python main.py run
```

Das Programm zeigt die Kosten noch einmal und startet erst, wenn du `ja` eingibst.

**Empfehlung:** Erst mit `TESTLAUF: true` und einem kleinen Ort testen. Passt das Ergebnis, `TESTLAUF: false` setzen und die gewünschten Orte eintragen.

Mit `Ctrl + C` kannst du abbrechen. Ein neuer `run` macht bei den noch offenen Suchen weiter.

## 5. Ergebnisse ansehen

Der genaue Pfad steht am Ende des Laufs.

- Normaler Lauf: `data/projects/<projektname>/final/`
- Testlauf: `data/projects/<projektname>/test/final/`

| Datei | Inhalt |
|---|---|
| `alles_komplett.xlsx` | passende Betriebe, deine Hauptliste |
| `manuelle_pruefung.xlsx` | unsichere Fälle, bitte selbst ansehen |
| `aussortiert.xlsx` | Duplikate, geschlossene, unpassende oder außerhalb liegende Betriebe |

**Wichtig:** `run`, `export` und `enrich` schreiben diese Dateien neu. Wenn du etwas von Hand änderst, speichere vorher eine Kopie an einem anderen Ort.

### E-Mails richtig lesen

| `email_status` | Bedeutung |
|---|---|
| `ok` | Domain nimmt Mails an und passt zum Betrieb oder ist ein Anbieter wie gmx.de |
| `unsicher` | fremde Domain, z. B. eine Webagentur, oder nicht eindeutig prüfbar |
| `ungueltig` | Domain nimmt keine Mails an, nicht verwenden |

`ok` beweist nicht, dass genau dieses Postfach existiert.

| `website_status` | Bedeutung |
|---|---|
| `ok` | erreichbar |
| `nicht_erreichbar` | kein Abruf möglich; im Browser kann die Seite trotzdem funktionieren |
| `social_media` | nur Facebook, Instagram oder Ähnliches |
| `portal` | Portal wie Treatwell statt eigener Website |
| `geparkt` | Domain steht zum Verkauf |
| `nicht_geprueft` | E-Mail-Suche lief noch nicht |
| `keine_website` | Google nennt keine Website |

## 6. Alle Befehle

| Befehl | Zweck | Google-Anfragen |
|---|---|---|
| `python main.py check` | Einstellungen und Key prüfen | keine, mit `--online` eine |
| `python main.py plan` | Vorschau und Kosten | keine |
| `python main.py run` | Suche starten | ja |
| `python main.py status` | Fortschritt und Trefferzahlen | keine |
| `python main.py export` | Excel aus vorhandenen Daten neu erstellen | keine |
| `python main.py enrich` | Excel neu erstellen und E-Mails suchen | keine |
| `python main.py projects` | alle Suchprofile anzeigen | keine |
| `python main.py commands` | Übersicht im Terminal | keine |

## 7. Kosten

- Nur Google-Anfragen kosten Geld. Die E-Mail-Suche ist kostenlos.
- Das Programm rechnet mit 35 $ je 1.000 Anfragen und 1.000 freien Anfragen pro Monat. Verbindlich ist die Google-Abrechnung.
- `MAX_GOOGLE_ANFRAGEN` gilt pro Lauf, das Freikontingent pro Monat. Mehrere Läufe zählen also zusammen.
- Fertige Suchen werden gespeichert und bei einem neuen `run` nicht noch einmal abgefragt.

## 8. Wenn etwas nicht klappt

| Meldung | Lösung |
|---|---|
| `no such file or directory: .venv/bin/activate` | Du bist im falschen Ordner. Erst mit `cd` in den Projektordner wechseln. |
| `command not found: python` | Umgebung aktivieren: `source .venv/bin/activate` |
| `ModuleNotFoundError` | Umgebung aktivieren, dann `pip install -r requirements.txt` |
| `PLACES_API_KEY fehlt` | Key in `.env` eintragen und speichern |
| `Google lehnt die Anfrage ab` | Key, Abrechnung und Aktivierung der Places API (New) prüfen |
| `Noch keine Rohdaten` | Erst eine Suche mit `run` starten |
| `Ort ... wurde in Deutschland nicht gefunden` | Schreibweise prüfen oder Stadt ergänzen: `Mitte, Berlin` |
| `Anfragelimit erreicht` | Liste ist unvollständig. `run` erneut starten oder das Limit erhöhen. |
| `contact enrichment failed` | Nur eine einzelne Website war nicht erreichbar, der Lauf geht weiter. |

Technische Details stehen in der [README](README.md).
