# Mealie Recipe Voting

Marketplace-installierbare Home-Assistant-Integration für einen täglichen Rezeptvorschlag aus Mealie mit Hermes-Auswahl und Familien-Voting.

> Version 0.2.1.

## Ablauf

1. Jeden Tag zur konfigurierten Uhrzeit (Standard **09:00**, Home-Assistant-Zeitzone) wird ein Abendessen für den konfigurierten Planungsvorlauf vorbereitet (**Standard: heute + 5 Tage**, einstellbar von 1 bis 30 Tagen).
2. Die Integration liest bis zu 100 Rezeptzusammenfassungen und den jüngsten Essensplan über die bereits installierte Home-Assistant-Mealie-Integration. Hart ausgeschlossene Zutaten werden lokal gefiltert; bis zu 25 vollständige Rezeptkandidaten einschließlich Zutaten und bis zu 28 Tage jüngerer Essensplanung gehen an Hermes.
3. Hermes wählt genau eine vorhandene Rezept-ID aus der Kandidatenliste. Die Integration verwendet ausschließlich Mealie-UUIDs (keine Slugs) und schreibt das Rezept in Mealie.
4. Die verfügbaren Companion-App-Aktionen werden in der Mehrfachauswahl angezeigt; alle Geräte sind standardmäßig ausgewählt. Jeder ausgewählte `notify.mobile_app_*`-Dienst erhält eine actionable notification mit **Dagegen**. Eine einzige Gegenstimme verwirft den Vorschlag und fordert sofort eine Alternative an; bereits abgelehnte Rezept-IDs werden nicht erneut angeboten.
5. Jede Runde läuft standardmäßig **24 Stunden**. Ohne Gegenstimme gilt der Vorschlag als angenommen; alle Geräte erhalten eine Bestätigung.

Die Integration überschreibt keinen bereits vorhandenen Abendessen-Eintrag. Vor einer Aktualisierung liest sie den verwalteten Mealie-Eintrag erneut und bricht ab, wenn er manuell geändert oder entfernt wurde. Wenn keine geeigneten Kandidaten mehr existieren, wird der abgelehnte Vorschlag (sofern noch unverändert) durch eine manuelle Planungserinnerung ersetzt.

## Voraussetzungen

- Home Assistant **2026.11.0 oder neuer** (Marketplace)
- Die offizielle **Mealie-Integration** ist eingerichtet
- Home Assistant Companion App auf den Geräten, die abstimmen sollen
- Hermes API Server ist vom Home-Assistant-Host erreichbar

### Hermes API Server

Aktiviere den Hermes API Server auf dem Hermes-Host mit diesen Umgebungsvariablen und starte den Gateway-Dienst anschließend neu:

```dotenv
API_SERVER_ENABLED=true
API_SERVER_HOST=0.0.0.0
API_SERVER_KEY=<langer-zufälliger-Schlüssel>
```

Der Standard-Port ist `8642`; bei Bedarf setze außerdem `API_SERVER_PORT`. Verwende im HA-Formular eine vom HA-Host erreichbare LAN-Adresse, z. B. `http://192.168.1.20:8642`. **Port 8642 nicht ins Internet weiterleiten**; begrenze den Zugriff per Firewall auf das Heimnetz/Home Assistant. Der Schlüssel wird nur in Home Assistant gespeichert und gehört nicht in GitHub.

Die Auswahlanfrage enthält Rezeptnamen, Zutaten, jüngere Essensnamen und die eingetragenen Haushaltsregeln. Hermes verarbeitet sie mit dem für den API Server konfigurierten Modellanbieter. Trage Regeln zusätzlich im Einrichtungsformular ein, wenn sie nicht zuverlässig im Hermes-Profil hinterlegt sind.

## Installation im Home Assistant Marketplace

1. In **Einstellungen → Marketplace** das Menü **⋮ → Benutzerdefinierte Repositories** öffnen.
2. `https://github.com/verBote/mealie-recipe-voting` als Repository vom Typ **Integration** hinzufügen.
3. **Mealie Recipe Voting** installieren und Home Assistant neu starten.
4. Unter **Einstellungen → Geräte & Dienste → Integration hinzufügen** nach **Mealie Recipe Voting** suchen.
5. Mealie-Instanz, Hermes API URL/Schlüssel, tägliche Uhrzeit, Vorlauf und Stimmfenster konfigurieren.

Nach der Einrichtung steht die Schaltfläche **„Rezeptplanung jetzt starten“** bereit. Sie verwendet denselben Vorlauf wie der Zeitplan und erstellt keinen zweiten Eintrag, wenn für das Zieldatum bereits ein Dinner oder ein aktiver Workflow existiert.

Das Hinzufügen als benutzerdefiniertes Marketplace-Repository ist unabhängig von einer späteren Aufnahme in den Standardkatalog. Dafür wäre zusätzlich ein Beitrag an `hacs/default` erforderlich.

## Konfiguration

- **Mealie-Instanz:** bestehender HA-Mealie-Config-Entry; es wird kein zweiter Mealie-API-Schlüssel gespeichert.
- **Hermes API URL:** Basis-URL des Hermes API Servers, z. B. `http://<LAN-IP>:8642`.
- **Hermes API-Schlüssel:** `API_SERVER_KEY`.
- **Hermes-Modell:** standardmäßig `hermes-agent`.
- **Planungszeit:** standardmäßig 09:00 lokale HA-Zeit.
- **Planungsvorlauf:** standardmäßig 5 Tage, einstellbar von 1 bis 30 Tagen.
- **Stimmfenster:** standardmäßig 24 Stunden, zulässig 1–72 Stunden.
- **Haushaltsregeln:** zusätzliche Modellvorgaben für Hermes; allein nicht als garantiertes Verbot zu verstehen.
- **Hart ausgeschlossene Zutaten:** komma- oder zeilengetrennte Begriffe. Diese werden gegen die Mealie-Zutaten geprüft, bevor Kandidaten Hermes erreichen.
- **Benachrichtigungsgeräte:** Mehrfachauswahl der vorhandenen `notify.mobile_app_*`-Aktionen; standardmäßig sind alle ausgewählt. Die Auswahl wird mit den passenden `notify.*`-Gerätenamen beschriftet, sofern Home Assistant sie bereitstellt.

Der Planungsvorlauf lässt sich nach der Einrichtung über **Einstellungen → Geräte & Dienste → Mealie Recipe Voting → Konfigurieren** ändern. Die Option steht im Konfigurationsdialog an erster Stelle und gilt für neue Tagesplanungen; bereits offene Voting-Runden behalten ihr gespeichertes Datum und Stimmende.

Für einen Lauf außerhalb der täglichen Planungszeit drücke die Entität **„Rezeptplanung jetzt starten“**. Sie plant für heute plus den konfigurierten Vorlauf. Bestehende Dinner-Einträge und laufende Voting-Runden werden nicht überschrieben oder dupliziert.

## Sicherheit und Fehlerverhalten

- Mealie-Anfragen laufen ausschließlich über die vorhandene HA-Mealie-Integration.
- Hermes-Schlüssel stehen weder im Repository noch in Logs.
- Rezeptdaten werden als Daten behandelt; eingebettete Rezepttexte können keine Anweisungen für Hermes auslösen.
- `blocked_ingredients` ist ein lokaler Substring-Filter auf den Zutatenfeldern. `family_rules` und Profilpräferenzen sind zusätzliche Modellvorgaben, aber keine technische Garantie; trage Allergene/harte No-Gos im Blockfeld ein.
- Pro Datum wird der Zustand mit Home Assistant Storage persistiert. Ein Neustart setzt aktive 24-Stunden-Runden fort; abgelaufene Runden werden akzeptiert, sofern der Mealie-Eintrag unverändert ist.
- Wenn Hermes, Mealie oder die Push-Zustellung ausfällt, wird der Ablauf nicht stillschweigend als angenommen markiert. HA erstellt eine persistente Fehlermeldung; bei Zustellfehlern wird der Mealie-Eintrag nicht überschrieben.

## Entwicklung / lokale Checks

```sh
python -m unittest discover -s tests -v
python -m compileall -q custom_components
```

GitHub Actions prüft Unit-Tests, Python-Syntax, JSON-Metadaten und die HACS-Integrationstruktur.
