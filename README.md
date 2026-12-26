# EinVault für Home Assistant

Die Custom Integration verbindet Home Assistant lokal mit EinVault. Sie zeigt Aktivitäten, Fütterungen, Spaziergänge, Gewicht, Medikamentengaben und offene Erinnerungen je Tier als Sensoren an. Über Actions lassen sich Einträge direkt in EinVault speichern.

## Einrichten

1. Kopiere `custom_components/einvault` in den Ordner `custom_components` deiner Home-Assistant-Konfiguration und starte Home Assistant neu. Im lokalen Docker-Setup wird der Ordner direkt eingebunden.
2. Öffne **Settings > Devices & services > Add integration** und suche nach **EinVault**.
3. Gib die EinVault-Basis-URL und ein API-Token mit **Full**-Zugriff ein. Im lokalen Compose-Netz lautet die Basis-URL `http://einvault:3000`.
4. Unter **Configure** kannst du das Abrufintervall und die Einstellung **Activity language** ändern. Für deutsche Aktivitätswerte bei englischer Oberfläche wähle **German**. Die Voreinstellungen sind 60 Sekunden und die Home-Assistant-Systemsprache.

Öffne **Last activity** und klappe **Attributes** auf, um Zeitpunkt, Notizen, Dauer und Untertypen der letzten Aktivität zu sehen, soweit diese vorliegen. Benutzerdefinierte Aktivitäten behalten ihren in EinVault vergebenen Namen. Automationen können den sprachunabhängigen API-Code im Attribut `activity_type` verwenden. Der Spielsensor verwendet EinVaults Standardtyp `play`.

Die Integration wurde für EinVault 1.17.0 und Home Assistant Core 2026.12.2 entwickelt. Die [API-Analyse](docs/api-analysis.md) beschreibt die verfügbaren Daten und die geplanten Erweiterungen.

## Tierprofil

Der Sensor **Profile** zeigt den aktuellen EinVault-Namen des Tiers. Da die
EinVault-API keine Profilfotos liefert, lässt sich ein Foto über Home Assistant
zuordnen. Lege die Bilddatei zum Beispiel unter `/config/www/haustier.jpg` ab
und ergänze `configuration.yaml`. Verwende dabei die Entity ID des Sensors
**Profile**, die unter **Settings > Devices & services > Entities** steht.

```yaml
homeassistant:
  customize:
    sensor.haustier_profile:
      entity_picture: /local/haustier.jpg
```

Füge den Eintrag unter einem bestehenden Abschnitt `homeassistant` beziehungsweise
`customize` ein, falls dieser bereits vorhanden ist. Nach dem Neustart kann
eine **Tile**-Karte mit `show_entity_picture: true` das Foto und den Namen anzeigen.
Home Assistant stellt Dateien unter `/local/` innerhalb des erreichbaren Netzes
ohne Anmeldung bereit.

## Einträge erfassen

Auf der Geräteübersicht führt **Visit** zu EinVault. Unter
**Configure** kannst du mit **EinVault URL for the browser** eine separate
Browser-Adresse angeben, wenn Home Assistant im Docker-Netz eine interne
Adresse nutzt. Für den lokalen Mac ist das zum Beispiel `http://localhost:3000`.

Unter **Controls** findest du am Instanzgerät **Sync now**. Bei Hunden und
Katzen erfasst **Log 30-minute walk** einen Spaziergang mit 30 Minuten Dauer.
Aktive benutzerdefinierte Aktivitäten sind als Buttons verfügbar. Quick Logs
erscheinen bei den in EinVault zugeordneten Tieren und erfassen ausschließlich
für das Tier des gedrückten Buttons. Bei Routinen mit Medikamentenschritten
führt EinVault auch die für dieses Tier vorgesehenen Gaben aus.

Unter **Developer tools > Actions** kannst du eine EinVault-Action auswählen und das Tier über den Device Selector angeben. Dieselben Actions lassen sich in Automatisierungen, Skripten und Dashboard-Buttons verwenden.

| Action | Zusätzliche Angaben |
|---|---|
| `einvault.log_activity` | `type`, optional `duration_minutes`, `subtypes` und bei `type: other` eine `custom_activity_id`. |
| `einvault.log_walk` | Optional `duration_minutes` und `subtypes`. |
| `einvault.log_meal` | Optional `subtypes`. Die EinVault-API bietet kein Mengenfeld für Fütterungen. |
| `einvault.log_weight` | `weight` und `unit` (`kg`, `lbs`, `g`, `oz`). |
| `einvault.log_health_event` | `type` und `title`, optional `vet_name`, `vet_clinic` oder bei Vorfällen `severity`. |
| `einvault.log_medication` | `medication_id` eines aktiven Medikaments. Erfasst eine verabreichte Gabe und kann eine verknüpfte Erinnerung abschließen. |
| `einvault.complete_reminder` | `reminder_id` einer offenen Erinnerung. Bei einer verknüpften Medikamentenerinnerung kann EinVault eine Gabe verbuchen. |
| `einvault.refresh` | `config_entry_id` der EinVault-Instanz. |

Die Erfassungs-Actions unterstützen optional `timestamp` und `notes`. Eine Uhrzeit ohne Offset wird in der Home-Assistant-Zeitzone interpretiert. Bei mehrdeutigen Uhrzeiten während der Zeitumstellung gib einen ISO-Zeitstempel mit Offset an. Ohne Zeitangabe verwendet EinVault den aktuellen Zeitpunkt.

Für die YAML-Ansicht im Action-Editor werden die HA-Geräte-ID als `device_id` und die EinVault-IDs als separate Felder angezeigt. Die Medikamenten- und Erinnerungs-IDs stehen unter **Attributes** der Sensoren **Last medication dose** und **Open reminders**. Die aktiven benutzerdefinierten Aktivitäten findest du in den Attributen von **Last successful sync** am Instanzgerät.

Jeder Schreibaufruf sendet einen Idempotenzschlüssel und wird einmal versucht. Eine Automation kann für denselben beabsichtigten Eintrag einen eigenen `idempotency_key` übergeben. Prüfe bei unklarem Schreibstatus in EinVault, ob der Eintrag vorliegt. Für eine Medikamentengabe nutze genau eine der Actions `log_medication` oder `complete_reminder`, wenn die Erinnerung mit diesem Medikament verknüpft ist. `log_health_event` mit `type: medication` erstellt einen allgemeinen Gesundheitseintrag.

Interaktive Aufrufe erfordern in Home Assistant die Steuerberechtigung für die zugehörige Entität. Bei einem bestätigten Erinnerungsabschluss endet der Vorgang. Ein erneut geöffnetes Vorkommen kann danach mit einem neuen Schlüssel abgeschlossen werden.

## Dashboard und Automatisierungen

### EinVault-Dashboard hinzufügen

1. Öffne **Settings > Dashboards > Add dashboard** und wähle unter **Community dashboards** die Vorlage **EinVault**.
2. Wähle unter **Pet** ein Tier oder **All pets**. Mit **All pets** erhält jedes Tier eine eigene Ansicht. Unter **Dashboard language** ist **German** vorausgewählt. Klicke auf **Next**.
3. Vergib einen Titel, lege bei Bedarf die Sichtbarkeit in der Seitenleiste fest und klicke auf **Create**.

Die Vorlage ist ab Home Assistant 2026.12 verfügbar. Lade die Home-Assistant-Seite nach Installation oder Update der Integration im Browser neu. Die Vorlage ordnet alle Entity- und Device-IDs automatisch zu. Sie zeigt Tageswerte samt Verlauf, Gewichtsverlauf, letzte Medikamentengaben, Erinnerungen und heutige Einträge. Das neue Dashboard wird erst mit **Create** hinzugefügt.

**Dashboard language** steuert die Beschriftung der Karten unabhängig von der Sprache der Home-Assistant-Oberfläche. Für die Bezeichnungen der Standardaktivitäten und ihrer Untertypen gilt die Integrationseinstellung **Activity language**.

### Schnellerfassung und freie Erfassung

**Schnellerfassung** zeigt die in EinVault eingerichteten und dem Tier zugeordneten Schnellaktionen (Quick Logs). Lege Namen, Schritte und Vorgaben direkt in EinVault fest. Eine eigene Aktivität erscheint hier als Button, sobald du sie in eine Schnellaktion aufnimmst.

Öffne unter **Freie Erfassung** den Button **Aktivität erfassen**. Das Tier ist durch die aktuelle Dashboard-Ansicht vorgegeben. Wähle im Dialog eine Standardaktivität, eine eigene EinVault-Aktivität oder ein aktives Medikament. Dauer und Untertypen erscheinen, wenn EinVault sie für die gewählte Aktivität und Tierart unterstützt. Zeitpunkt und Notizen sind optional. Bei Medikamenten bestätigst du, dass du die Gabe bereits verabreicht hast. Der Dialog schließt sich nach bestätigtem Speichern.

Mit **EinVault synchronisieren** unter **Freie Erfassung** liest du neue Schnellaktionen und eigene Aktivitäten sofort ein. Den gleichen Abruf findest du in **Settings > Devices & services > EinVault** beim EinVault-Instanzgerät unter **Controls > Sync now**.

Im erzeugten Dashboard kannst du unter **Freie Erfassung > Gewicht erfassen** eine neue Messung für das ausgewählte Tier speichern. Gib das Gewicht und die Einheit ein. Zeitpunkt und Notiz sind optional.

Für ein bestehendes Dashboard mit Sections-Layout kannst du die Schnellerfassung einzeln hinzufügen. Öffne **Edit dashboard**, füge eine Sektion hinzu und wähle **Automatic section > Community sections > EinVault Quick Logs**. Wähle unter **Pet** das zugehörige Tier. Die Sektion zeigt dessen Schnellaktionen als native Buttons und übernimmt neu synchronisierte Schnellaktionen automatisch.

### Einträge korrigieren

Im erzeugten Dashboard öffnest du unter **Einträge korrigieren** den passenden Dialog für Aktivitäten oder Gewichtsmessungen. In einem bestehenden Sections-Dashboard kannst du unter **Edit dashboard > Automatic section > Community sections** die Sektion **EinVault Corrections** hinzufügen und unter **Pet** das Tier wählen. Die Sektion ist auch in der YAML-Vorlage enthalten.

- **Aktivitäten korrigieren** benötigt EinVault 1.19 oder neuer. Wähle den Eintrag anhand von Zeitpunkt, Aktivität und Notiz. Du kannst Notiz, Dauer und Zeitpunkt bearbeiten oder den einzelnen Eintrag nach Bestätigung löschen. Über **Ältere Einträge** erreichst du frühere Aktivitäten.
- **Gewichtsmessung löschen** benötigt EinVault 1.18 oder neuer. Wähle die Messung anhand von Datum und Gewicht und bestätige das Löschen. Bei Bedarf erfasst du den Ersatz anschließend über **Freie Erfassung > Gewicht erfassen** oder die Action **Log weight**. Der aktuelle Gewichtssensor wird aktualisiert. Der importierte Gewichtsverlauf wird beim nächsten vollständigen Archivabgleich neu berechnet.

Die Bearer-API prüft den Vollzugriff eines EinVault-Mitglieds oder Administrators. Home Assistant prüft die Steuerberechtigung für die passende Entität des Tiers. Die Actions `einvault.update_activity`, `einvault.delete_activity` und `einvault.delete_weight` verwenden dieselbe Prüfung. Gib dort `device_id`, die exakte `record_id` und bei älteren Einträgen den `offset` der passenden API-Listenseite an. Heruntergeladene Listen können sich durch neue Einträge verschieben. Wähle den Eintrag in diesem Fall erneut aus.

### Weitere Vorlagen

- **[Dashboard-YAML](examples/dashboard.yaml)**. Erstelle unter **Settings > Dashboards** ein eigenes Dashboard und füge das YAML über **Edit dashboard > Raw configuration editor** ein. Ersetze die Sensor- und To-do-Referenzen durch die Entity IDs deines Tiers. Die Entity IDs findest du unter **Settings > Devices & services > Entities**. Öffne unter **Settings > Devices & services > Devices** das gewünschte Tier und übernimm den Wert von **Diagnostic > Device ID**, wo `REPLACE_WITH_EINVAULT_DEVICE_ID` steht. Für Tiere ohne Spaziergang-Sensoren kannst du die entsprechenden Karten und den Button entfernen.
- **[Skripte für Eingabemasken](examples/scripts.yaml)**. Füge die Skripte zu deiner Home-Assistant-Datei `scripts.yaml` hinzu und lade **Scripts** neu. Passe `pet_device_id`, `medication_sensor` und `activity_sensor` an. Für andere Tierarten prüfe auch die angebotenen Untertypen. **Leckerli**, **Spaziergang**, **Spielen**, **Medikament** und **Weitere Aktivität** öffnen das jeweilige Formular. **Run** speichert den Eintrag. Den nativen Skriptdialog schließt du mit **X**. Die Formulare für Medikamente und eigene Aktivitäten akzeptieren den genauen EinVault-Namen. Optional kannst du Namen als Auswahlwerte unter `fields.medication.selector.select.options` beziehungsweise `fields.activity.selector.select.options` hinterlegen. Bestätige die Gabe erst nach der Verabreichung.
- **[Beispielautomatisierungen](examples/automations.yaml)**. Kopiere die gewünschten Einträge in deine Automationskonfiguration und ersetze die Geräte-, Entity- und Notify-IDs. Beim ZHA-Beispiel ermittelst du `device_id` und `command` über **Developer tools > Events**, indem du auf `zha_event` hörst und den Taster drückst. Die letzte Automation lauscht auf `einvault_example_walk_completed` mit `duration_minutes` in den Event-Daten. Dieses Ereignis lässt sich über **Developer tools > Events** oder aus einem Skript auslösen.

Die Verlaufsdiagramme zeigen Home Assistants aufgezeichnete Sensorwerte ab Einrichtung. Die Tagesliste zeigt bis zu 20 der neuesten Aktivitäten mit Notizen, Dauer und Untertypen, soweit vorhanden. Der Zähler enthält alle Aktivitäten des Tages. Ältere Werte wie **Last treat** können erst nach weiteren Abrufen erscheinen. Die Integration durchsucht dafür pro Abruf höchstens eine zusätzliche ältere Seite je Tier und prüft abgeschlossene Suchen täglich erneut. Die Karte **Erinnerungen** zeigt alle offenen Erinnerungen des Tiers nach **Überfällig** und **Anstehend**, jeweils mit Titel, Fälligkeit in der Home-Assistant-Zeitzone und vorhandener Beschreibung. Notizen zur letzten Wiegung sowie Dosierung und Anleitung des zuletzt verabreichten Medikaments stehen in den Entitätsdetails. EinVaults Bearer-API liefert bei benutzerdefinierten Aktivitäten das separate Feld **Anleitung** nicht.

Die Karte **Erinnerungen erledigen** nutzt die native To-do-Liste **Reminders** des Tiers. Wähle die zugehörige `todo.…`-Entity-ID aus deiner Installation. Ein Häkchen schließt den Eintrag in EinVault ab. Bei einer verknüpften Medikamentenerinnerung kann EinVault dabei auch die Gabe verbuchen. Ändere das Fälligkeitsdatum bei Bedarf direkt in EinVault. Die Bearer-API bietet keinen Schreibzugriff auf das Fälligkeitsdatum.

Die Karte **Letzte Medikamentengaben** zeigt bis zu fünf von Home Assistant erfasste Gaben pro Tier mit Name und Zeitpunkt. EinVault liefert beim Abruf nur die jeweils letzte Gabe pro Medikament. Home Assistant behält erkannte Gaben lokal über Neustarts hinweg und entfernt Einträge, die der aktuell sichtbaren letzten Gabe widersprechen. Änderungen an älteren einzelnen Gaben erscheinen nur, wenn sie die letzte Gabe beeinflussen.

## EinVault-Historie synchronisieren

Aktiviere **Synchronize EinVault history** unter **Settings > Devices & services > EinVault > Configure** für die gewünschte Instanz. Der Erstimport startet im Hintergrund. Nach jedem Durchlauf wartet die Integration 15 Minuten, bevor sie die verfügbaren Daten erneut einliest. Für EinVaults Rate-Limit werden die Archivabrufe zeitlich verteilt.

Home Assistant speichert das Archiv lokal mit den ursprünglichen Zeitangaben. **Get EinVault history** (`einvault.get_history`) unter **Developer tools > Actions** zeigt mit `category: summary` den Stand und die Anzahl der gespeicherten Einträge. Wähle eine Kategorie, um die Einträge abzurufen. Mit **Companion** kannst du tierbezogene Kategorien eingrenzen. Für weitere Seiten übergib den zurückgegebenen `next_offset` als `offset`. Der Abruf erfordert Administratorrechte in Home Assistant.

Mit aktivem Recorder gibt `weight_statistics` zwei Statistik-IDs je Haustier zurück. Verwende `trend_statistic_id` für die durchgehende Gewichtskurve. Sie zeigt für jeden Tag den letzten bis dahin bekannten Messwert. Die Linie beginnt am Tag der ersten Messung. `statistic_id` enthält die ursprüngliche Statistik mit Stundenwerten aus den tatsächlichen Messungen. Messungen mit ihrem exakten Zeitpunkt findest du in der Kategorie `weight`.

```yaml
type: statistics-graph
title: Gewicht aus EinVault
entities:
  - entity: "REPLACE_WITH_TREND_STATISTIC_ID"
    name: Zuletzt bekanntes Gewicht
period: day
stat_types:
  - mean
days_to_show: 365
```

Die öffentlichen EinVault-Endpunkte liefern unter anderem Aktivitäten, Gewicht, Gesundheitsereignisse, Notizen und Erinnerungen. Der Umfang hängt von den Berechtigungen des EinVault-Tokens ab. Medikamentendaten enthalten nur die letzte Gabe je Medikament. Die API hat keine datumsübergreifende Journalliste. Für frühere Journale gib **Journal import start date** an. Pro Durchlauf werden neben dem heutigen Journal bis zu sieben ältere Tage je Tier abgefragt, einschließlich späterer Durchläufe zum Erkennen alter Änderungen. Ohne Startdatum wird der heutige Eintrag aktualisiert.

Das Archiv bildet die verfügbaren Listen bei erfolgreichen Synchronisierungen ab. Einträge, die EinVault aus diesen Listen entfernt, fallen aus der nächsten Kopie. Ein ausgeschalteter Abgleich stoppt weitere Importe. Beim Entfernen der EinVault-Konfiguration wird ihr lokales Archiv gelöscht. Bereits aufgezeichnete Statistiken liegen im Recorder.

## Lokale Entwicklung

Für Zugriffe auf die lokalen Entwicklungs-APIs brauchst du eine `.env` im
Projektverzeichnis. Falls du noch keine `.env` hast, kopiere die
[`.env.example`](.env.example).

```sh
cp .env.example .env
```

Starte die lokalen Instanzen von EinVault und Home Assistant.

```sh
docker compose --profile ha-dev up -d
```

Lege bei der Einrichtung in jeder Anwendung selbst ein Token an und trage
beide Werte in deine `.env` ein.

- `EINVAULT_TOKEN_DEV` ermöglicht den Zugriff auf die lokale EinVault-API. Erstelle das API-Token in EinVault unter `http://localhost:3000` mit **Full**-Zugriff für die Integration.
- `HOMEASSISTANT_TOKEN_DEV` ermöglicht den Zugriff auf die lokale Home-Assistant-API. Erstelle das Zugriffstoken in Home Assistant unter `http://localhost:8123`.

Home Assistant lädt Änderungen am Python-Code nach einem Neustart.

Die Mock-Tests lassen sich in einem isolierten Home-Assistant-Container ausführen.

```sh
docker run --rm --network none --entrypoint python -e PYTHONPATH=/project \
  -v "$PWD/custom_components:/project/custom_components:ro" \
  -v "$PWD/tests:/project/tests:ro" \
  ghcr.io/home-assistant/home-assistant:2026.12.2 -m unittest discover -s /project/tests
```

Für die Veröffentlichung ist das Paketformat mit [hacs.json](hacs.json) vorbereitet. Das vorgesehene Repository ist `netgitdom/homeassistant-einvault`. Ein veröffentlichtes Repository kann unter **Settings > Marketplace > Custom repositories** hinzugefügt werden. Die GitHub-Validierung prüft Ruff, Mock-Tests, hassfest und die HACS-Paketstruktur.

## Lizenz

Die Integration steht unter der [MIT-Lizenz](LICENSE).
