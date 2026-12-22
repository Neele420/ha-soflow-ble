# SoFlow BLE (Community Edition) für Home Assistant

[![Release](https://img.shields.io/github/v/release/Neele420/ha-soflow-ble?label=release)](https://github.com/Neele420/ha-soflow-ble/releases)
[![HACS](https://github.com/Neele420/ha-soflow-ble/actions/workflows/hacs.yml/badge.svg)](https://github.com/Neele420/ha-soflow-ble/actions/workflows/hacs.yml)
[![Hassfest](https://github.com/Neele420/ha-soflow-ble/actions/workflows/hassfest.yml/badge.svg)](https://github.com/Neele420/ha-soflow-ble/actions/workflows/hassfest.yml)
[![Tests](https://github.com/Neele420/ha-soflow-ble/actions/workflows/tests.yml/badge.svg)](https://github.com/Neele420/ha-soflow-ble/actions/workflows/tests.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![License: PolyForm NC](https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-lightgrey)](LICENSE.md)

Eigene Home-Assistant-Integration für SoFlow-E-Scooter der **SO-One-Pro-Familie**
(SO4 Pro GT / GT2, SO4 Pro Core2, SO One Pro). Sie arbeitet lokal per Bluetooth, ohne Handy
und ohne Cloud:

- **Reifendruck und -temperatur** beider ANPC-Reifensensoren. Sie werden passiv empfangen.
- **Akkustand**, Spannung, Gesamtkilometer, Fehler und Firmware. Dafür verbindet sich HA kurz mit dem Scooter.
- **Warnungen** als Problem-Sensoren: Reifendruck außerhalb des Bereichs, Akku niedrig,
  Reifensensor meldet sich nicht. Die Grenzen sind einstellbar.
- **Blueprint** für Handy-Benachrichtigungen.

> **Status: erste Version, in echten Installationen noch kaum getestet.** Das Protokoll-Modul ist
> mit echten Bluetooth-Mitschnitten getestet (`tests/test_protocol.py`). Fehlerberichte bitte über
> die [Issues](https://github.com/Neele420/ha-soflow-ble/issues).

## Herkunft

Diese Integration basiert auf der Original-App **„Laufbursche Edition“ von Laufbursche**
(<https://github.com/Laufbursche42/sf-lb-edition>). Daraus stammen das Bluetooth-Protokoll, die
Verschlüsselung, die Auswertung der Echtzeitdaten und der Reifensensoren. Sie ist kein Projekt von
Laufbursche und wird nicht von Laufbursche betreut.

## Voraussetzungen

- Home Assistant 2024.8 oder neuer.
- Bluetooth-Empfang am Abstellplatz des Scooters, über den Bluetooth-Adapter des HA-Rechners oder
  einen [ESPHome Bluetooth Proxy](https://esphome.io/components/bluetooth_proxy.html). Für die
  Akkuabfrage muss der Proxy aktive Verbindungen erlauben (`active: true`).

## Installation über HACS

1. In HACS das Menü oben rechts öffnen → **Benutzerdefinierte Repositories**.
2. `https://github.com/Neele420/ha-soflow-ble` eintragen, Typ **Integration**, hinzufügen.
3. **SoFlow BLE (Community Edition)** suchen → **Herunterladen**.
4. Home Assistant neu starten.

### Manuell

Den Ordner `custom_components/soflow_ble` nach `config/custom_components/soflow_ble` kopieren und
Home Assistant neu starten.

## Einrichten

1. Den Scooter einschalten und **in der Handy-App trennen**. Solange ein Handy verbunden ist, ist
   er unsichtbar.
2. HA bietet den Scooter unter *Einstellungen → Geräte & Dienste* als „Entdeckt“ an. Sonst
   *Integration hinzufügen → SoFlow BLE*. Viele Scooter (z. B. GT 2) melden sich nur als „SoFlow“
   und wechseln alle paar Minuten ihre Bluetooth-Adresse. Die Integration erkennt sie deshalb an
   der Seriennummer, die sie mitsenden, und erscheint in der Liste als „SoFlow SFSGT…“. Ältere
   Geräte ohne Seriennummer prüft HA mit einer kurzen Verbindung. Nimmt der Scooter keine an,
   kannst du ihn trotzdem einrichten: Der Reifendruck braucht keine Verbindung.
3. **Reifensensoren zuordnen:** Die Sensoren senden keine Radposition. Auf der Geräteseite
   *Reifensensor vorne anlernen* drücken und dann den vorderen Sensor ab- und wieder anschrauben.
   Das Gleiche für hinten. Immer nur einen Sensor anfassen. Alternativ unter *Konfigurieren* aus der
   Liste der gerade gehörten Sensoren auswählen.

## Optionen

| Option | Standard | Bedeutung |
|---|---|---|
| Vorne / hinten: warnen unter / über | 2,2 / 3,5 bar | Sollbereich je Rad |
| Akku: warnen unter | 20 % | Grenze für *Akku niedrig* |
| Reifensensor schweigt länger als | 0 h (aus) | Die Sensoren schlafen im Stand, deshalb standardmäßig aus. Bei 0 gibt es den Sensor „Reifensensor ohne Meldung“ nicht |
| Akku höchstens abfragen alle | 30 min | 0 = nur über den Knopf *Akku jetzt abfragen* |

## Benachrichtigung (Blueprint)

HACS installiert den Blueprint nicht mit. So importierst du ihn einmal:

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FNeele420%2Fha-soflow-ble%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fsoflow_ble%2Fscooter_warning.yaml)

oder *Einstellungen → Automationen & Szenen → Blueprints → Blueprint importieren* mit
`https://github.com/Neele420/ha-soflow-ble/blob/main/blueprints/automation/soflow_ble/scooter_warning.yaml`.
Danach eine Automation daraus erstellen und die Warn-Sensoren sowie dein Handy auswählen.

## Gut zu wissen

- **Akkuwert nur bei eingeschaltetem Scooter:** Er ist nur sichtbar, wenn er eingeschaltet ist und
  kein Handy verbunden ist. Sonst bleibt der letzte Wert stehen, siehe *Letzte Scooter-Abfrage*.
  Ist er älter als zwei Abfrageintervalle (mindestens 1 h; bei Abfrage 0: 24 h), zeigt
  *Abfragestatus* „veraltet“, und Akku, Spannung, Gesamtkilometer und Fehler haben das Attribut
  `stale: true` (Stand im Attribut `last_update`).
- **Kurze Blockade der Handy-App:** Während einer Abfrage (wenige Sekunden) kann sich die Handy-App
  nicht verbinden. Wenn das stört, die Abfrage auf 0 stellen und nur den Knopf nutzen.
- **Andere SoFlow-Modelle** nutzen andere Protokollvarianten und werden nicht unterstützt.

## Fehlersuche

```yaml
logger:
  default: info
  logs:
    custom_components.soflow_ble: debug
```

## Lizenz und Marken

PolyForm Noncommercial License 1.0.0 mit den Zusatzbedingungen der Original-App, siehe
[LICENSE.md](LICENSE.md). Nur für nichtkommerzielle Nutzung.

„SoFlow“ und andere Produktnamen sind Marken ihrer jeweiligen Inhaber. Dieses Projekt ist
unabhängig und steht in keiner Verbindung zu SoFlow, Laufbursche oder Home Assistant. Der Name
„SoFlow“ dient nur zur Beschreibung, mit welchen Scootern die Integration funktioniert.
