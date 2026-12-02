# Lieferroute als Web-App (auf dem Home Assistant Green)

Die App läuft auf deinem HA Green und ist zusätzlich als **eigene Web-App** erreichbar,
z. B. unter `https://lieferung.fischgaertnerei.at` – mit eigenem Icon am Startbildschirm,
Vollbild, eigenem Login und voller Standortfreigabe.

---

## Teil 1 – Add-on installieren bzw. aktualisieren (ca. 15 min)

**Neu installieren**

1. Einstellungen → Add-ons → Add-on-Store → **Samba share** installieren, Passwort setzen, starten.
2. Am PC `\\homeassistant.local\addons` öffnen (Mac: Finder → Gehe zu → Mit Server verbinden →
   `smb://homeassistant.local/addons`).
3. Den Ordner **`lieferroute`** aus der ZIP-Datei dorthin kopieren
   (danach gibt es `addons/lieferroute/config.yaml`).
4. Add-on-Store → oben rechts ⋮ → **Nach Updates suchen** → Seite neu laden →
   unter **Lokale Add-ons** *Lieferroute* → **Installieren** (dauert einige Minuten).

**Schon installiert?** Dateien im Ordner `addons/lieferroute` ersetzen → im Add-on ⋮ → **Neu erstellen**.
Kunden und Tour bleiben erhalten.

## Teil 2 – Konfiguration

Im Add-on unter **Konfiguration**:

- **tomtom_key**: kostenloser Schlüssel von https://developer.tomtom.com (Dashboard → Keys)
- **benutzer**: ein Eintrag pro Person, die die Web-App nutzen darf. Im YAML-Modus z. B.:

```yaml
benutzer:
  - name: Dominik
    passwort: ein-langes-passwort
  - name: Lisa
    passwort: ein-anderes-passwort
```

Speichern → Reiter **Info** → „In Seitenleiste anzeigen“ → **Starten** (bzw. Neu starten).

Der Vorname wird als Unterschrift in der WhatsApp-Nachricht verwendet
(„Liebe Grüße, Lisa von der Fischgärtnerei“). Wer aus der Liste entfernt wird, ist sofort abgemeldet.

Innerhalb von Home Assistant (Seitenleiste) braucht es keinen eigenen Login – dort gilt der HA-Login.

## Teil 3 – Eigene Adresse über Cloudflare (ca. 30 min, kostenlos)

Damit das Handy die App von unterwegs erreicht, ohne Ports am Router zu öffnen, wird ein
**Cloudflare-Tunnel** verwendet. Voraussetzung: eine Domain, deren DNS bei Cloudflare liegt.

**Domain – zwei Möglichkeiten**

- **fischgaertnerei.at zu Cloudflare umziehen** (kostenloses Konto): Cloudflare übernimmt die
  bestehenden DNS-Einträge. Website und E-Mail laufen weiter, wenn alle Einträge korrekt übernommen
  werden – **vorher mit eurem Webhoster abklären**, dann die Nameserver beim Registrar umstellen.
- **Eigene Zusatz-Domain** direkt bei Cloudflare kaufen (meist ca. 10–15 € im Jahr).
  Kein Risiko für Website und E-Mail.

**Cloudflared-Add-on**

1. Das Add-on **Cloudflared** installieren – Anleitung und Repository:
   https://github.com/homeassistant-apps/app-cloudflared
2. In dessen Konfiguration (Domain anpassen):

```yaml
external_hostname: ""
additional_hosts:
  - hostname: lieferung.fischgaertnerei.at
    service: http://local-lieferroute:8100
```

   `external_hostname` bleibt leer – damit wird **nur die Lieferroute** veröffentlicht,
   nicht dein ganzer Home Assistant. `local-lieferroute` ist der interne Name dieses Add-ons.
3. Cloudflared starten → im **Protokoll** erscheint ein Link → im Browser öffnen und bei
   Cloudflare bestätigen. Der DNS-Eintrag wird automatisch angelegt.
4. Am Handy `https://lieferung.fischgaertnerei.at` öffnen → Anmeldeseite erscheint.

## Teil 4 – Auf den Startbildschirm

- **iPhone:** Adresse in **Safari** öffnen → anmelden → Teilen-Symbol → **Zum Home-Bildschirm**
- **Android:** Adresse in **Chrome** öffnen → anmelden → Menü ⋮ → **App installieren**
  (oder „Zum Startbildschirm hinzufügen“)

Beim ersten Fahrtstart fragt das Handy nach der **Standortfreigabe** → erlauben
(iPhone: „Beim Verwenden der App“).

Die Anmeldung bleibt 90 Tage gültig. Abmelden: ganz unten in der App.

---

## Teil 5 – Odoo & SumUp anbinden (ab Version 2.0)

**Erst mit einer Testkopie probieren!** In Odoo unter *Einstellungen → Datenbanken* (bzw. Odoo.sh: Staging) eine Kopie anlegen und `odoo_url`/`odoo_db` zuerst auf diese Kopie zeigen lassen.

### In Odoo vorbereiten
1. **Benutzer „Lieferroute“** anlegen mit den Rechten *Verkauf: Benutzer*, *Lager: Benutzer*, *Rechnungsstellung: Fakturist*.
2. Als dieser Benutzer: *Mein Profil → Kontosicherheit → Neuer API-Schlüssel*. Den Schlüssel **nur** in die Add-on-Konfiguration eintragen – nie per Chat, Mail oder WhatsApp weitergeben. (Odoo 19: Schlüssel gilt max. 3 Monate, dann neuen erstellen.)
3. **Zahlungskonten (Journale):** eines für Bargeld (Standard-Name „Bargeld“) und eines für Kartenzahlungen, z. B. „SumUp“ (Typ *Bank*). Die Namen müssen mit der Konfiguration übereinstimmen.
4. **Pfandartikel:** Kisten, Deckel, Gitter … werden aktuell nur mengenmäßig geführt: die App schreibt sie in die Notiz des Lieferscheins und als Notiz beim Kunden (Chatter). Eigene Pfandprodukte sind dafür nicht nötig.
5. *Lager → Einstellungen → „E-Mail-Bestätigung“* **aus** lassen, sonst kommt der Lieferschein doppelt.
6. Verkaufsprodukte am besten mit Rechnungsrichtlinie **„Gelieferte Mengen“**.

### Add-on-Konfiguration
| Option | Beispiel |
|---|---|
| `odoo_url` | `https://fischgaertnerei.odoo.com` |
| `odoo_db` | Name der Datenbank |
| `odoo_login` | Login des API-Benutzers (nur für Odoo 18 nötig) |
| `odoo_api_key` | der API-Schlüssel |
| `odoo_journal_bar` / `odoo_journal_karte` | `Bargeld` / `SumUp` |
| `sumup_affiliate_key` | Partnerschlüssel aus dem SumUp-Entwicklerportal |
| `sumup_app_id` | die zum Schlüssel registrierte App-ID |
| `oeffentliche_adresse` | deine Cloudflare-Adresse, z. B. `https://lieferung.fischgaertnerei.at` |
| `odoo_buero_benutzer` | wer die Aufgaben bekommt, z. B. Login von Lisa |

### Ablauf in der App
- **Tour → „Lieferungen aus Odoo laden“**: holt alle offenen Auslieferungen bis heute. Kunden werden zugeordnet oder neu angelegt (mit Telefon/E-Mail), Auftrag und Betrag stehen beim Stopp.
- **Beim Kunden**: Leergut eingeben → **„Erledigt, weiter“** bestätigt die Lieferung in Odoo und sendet den Lieferschein mit Leergut (abgegeben/zurück, Bestand beim Kunden).
- **Zahlung**: *Bar*, *Karte* oder *Überweisung* wählen. Erst danach geht **„Rechnung senden“**:
  - Bar → Rechnung wird gebucht, als bezahlt markiert und gesendet.
  - Karte → „Mit SumUp kassieren“ öffnet die SumUp-App mit dem Betrag; nach erfolgreicher Zahlung kommt man zurück, die Zahlung ist bestätigt → Rechnung (bezahlt) senden. Klappt der Rücksprung nicht: „Zahlung ist erfolgt (manuell bestätigen)“.
  - Überweisung → Rechnung wird offen gesendet.
- Rechnung vergessen? In der Liste bei erledigten Stopps **„Rechnung“** drücken.
- Kein Netz? Die Buchungen warten am Handy und werden automatisch nachgesendet. Nichts wird doppelt gebucht.
- Beim Kunden kann „Lieferschein automatisch per E-Mail senden“ abgeschaltet werden.

### Bestellungen, Mengen und Kundenwünsche (ab 2.1)
- **Menge ändern** (im Zahlungsbereich beim Kunden): Nimmt der Kunde mehr oder weniger, Mengen anpassen – der Auftrag in Odoo wird geändert, die Rechnung richtet sich danach (Abrechnung nach bestellter Menge). Nach einer gebuchten Rechnung geht das nur noch per Gutschrift in Odoo.
- **Neue Bestellung**: übernimmt die heutige Bestellung als Vorlage („Wie heute“, „Hälfte“, einzelne Mengen, weitere Produkte suchen), dazu Liefertermin und Wunsch. In Odoo entsteht ein **Angebot** mit einer Aufgabe fürs Büro („Angebot prüfen und bestätigen“). Erst nach der Bestätigung im Büro erscheint es als Lieferung in der nächsten Tour.
- **Notiz / Wunsch** – drei Arten:
  - *Nächste Lieferung* (z. B. „Flyer mitbringen“): steht vor der Abfahrt in der Planung, erscheint beim Kunden zum Abhaken; nicht Abgehaktes bleibt fürs nächste Mal.
  - *Dauerhaft* (z. B. „Hintereingang“): kommt in die Kundennotiz.
  - *Fürs Büro* (z. B. „nächstes Mal nur die Hälfte“): wird in Odoo als Aufgabe angelegt.
  Alles steht zusätzlich als Notiz beim Kunden in Odoo. Diktieren geht über das Mikrofon der iPhone-Tastatur.
- Option `odoo_buero_benutzer`: Login oder Name des Odoo-Benutzers, der die Aufgaben bekommt (z. B. Lisa). Leer = der API-Benutzer.

## Teil 6 – Zentrale am PC
- Adresse: deine App-Adresse + `/zentrale`, z. B. `https://lieferung.fischgaertnerei.at/zentrale` (oder in der App unten „Zentrale öffnen“). Gleiche Anmeldung wie die App.
- Zeigt jedes Lieferauto auf der Karte (TomTom), den nächsten Stopp mit Ankunftszeit, alle offenen Stopps, Rückkehrzeit, erledigte Stopps mit Uhrzeit und die Kühlbox-Temperatur. Aktualisiert sich alle 15 Sekunden.
- In der App unter den Einstellungen bei **Fahrzeug** den Namen eintragen (z. B. „T6“) – so heißt das Auto in der Zentrale, und so wird der Kühlbox-Fühler zugeordnet.
- Wichtig: Das iPhone meldet den Standort nur, solange die Lieferroute offen ist (iOS stoppt Web-Apps im Hintergrund). Während Navigation über CarPlay läuft und die App am Handy offen bleibt, passt das.

## Teil 7 – Kühlbox-Temperatur (Govee, Alternative ohne Bluefy)
1. Govee **H5179** (WLAN) in die Kühlbox, in der Govee-App einrichten und mit dem **Hotspot des iPhones** im Auto verbinden (Hotspot während der Tour eingeschaltet lassen).
2. In der Govee-App: *Profil → Einstellungen → Über uns → API-Schlüssel beantragen*. Schlüssel in die Add-on-Konfiguration bei `govee_api_key` eintragen.
3. Geräte-Kennung herausfinden: im Browser `…/api/govee/geraete` öffnen (angemeldet) – dort steht `geraet` (sieht aus wie eine MAC-Adresse).
4. In der Konfiguration bei `kuehlboxen` je Auto eintragen:
   ```yaml
   kuehlboxen:
     - fahrzeug: T6
       govee_geraet: "AA:BB:CC:DD:EE:FF:00:11"
       govee_modell: H5179
   ```
5. `kuehlbox_max_grad` = Warngrenze (Standard 4 °C).

Ergebnis: Temperatur steht in der App und in der Zentrale, bei jedem „Erledigt“ auf dem Lieferschein („Kühlbox bei Übergabe: 2,4 °C um 10:42“). Über der Grenze warnt die App (höchstens alle 30 min). Der Server fragt einmal pro Minute ab; Werte älter als 15 min werden nicht auf den Lieferschein geschrieben. Govee ist kein geeichter Kühlketten-Logger – für Kontrollen mit Zertifikat später z. B. Teltonika EYE Sensor EN12830.

## Teil 8 – Kühlbox-Logger RuuviTag (empfohlen, ab 2.2)
**Was du brauchst:** einen RuuviTag Pro (IP67/68/69K, wasserfest) pro Kühlbox und auf dem iPhone die kostenlose App **Bluefy – Web BLE Browser** (Safari kann kein Bluetooth).

**Einrichten (einmalig):**
1. RuuviTag in die Kühlbox legen. Ein Update mit der Ruuvi-Station-App ist nur nötig, wenn er sehr alt ist (Firmware 3.x mit Verlaufsspeicher).
2. Auf dem iPhone in **Bluefy** deine Lieferroute-Adresse öffnen und anmelden (ein Lesezeichen in Bluefy anlegen). Für Touren ab jetzt die Lieferroute **in Bluefy** öffnen, nicht über das Safari-Symbol am Homebildschirm.
3. Unten bei *Fahrzeug* den Namen eintragen (z. B. T6), dann **Fühler koppeln** → im iPhone-Fenster den „Ruuvi …“ antippen.

**Während der Tour – läuft automatisch:**
- **Fahrt starten** verbindet den Fühler und holt die Werte aus seinem Speicher (er misst alle 5 min, speichert ca. 10 Tage).
- Live-Temperatur in der Fahrt und in der Zentrale; über der Grenze (`kuehlbox_max_grad`, Standard 4 °C) warnt die App.
- **Handy beim Kunden:** Die Verbindung reißt ab – das ist eingeplant. Der Lieferschein wartet; sobald du wieder im Auto bist, verbindet sich die App von selbst (alle 20 s ein Versuch), holt die fehlenden Werte und trägt die Temperatur zum Zeitpunkt der Übergabe ein: „Kühlbox bei Übergabe: 3,4 °C (Logger 10:42)“. Gab es beim Kunden einen höheren Wert, steht er dabei. Kommt in 20 min kein Wert, geht der Lieferschein ohne Temperatur raus.
- Bleibt das Handy die ganze Zeit im Auto, steht die Temperatur sofort auf dem Lieferschein.
- Die App muss dafür offen sein (iOS lässt Bluetooth im Hintergrund nicht zu). Verlangt Bluefy nach einem Neustart eine Bestätigung, erscheint in der Fahrt der Knopf **Kühlbox-Fühler verbinden** – einmal antippen.

**HACCP-Nachweis:** Die ganze Kurve wird am Home Assistant gespeichert (2 Jahre). In der Zentrale: Kurve je Fahrt mit Grenzlinie und **CSV heute** (Excel-tauglich). Alle Daten: `…/api/kuehlkurve.csv?fahrzeug=T6` (optional `&von=`/`&bis=` als Unix-Zeit).

Hinweis: Der RuuviTag ist genau (Pro: ±0,1 °C), aber kein nach EN12830 zertifizierter Logger.

## Gut zu wissen

- **Daten:** Kunden und Tour liegen in `/data/lieferroute.json` am HA Green und sind im normalen
  Home-Assistant-Backup enthalten. Web-App und HA-Seitenleiste zeigen dieselben Daten.
- **Funkloch:** Die Oberfläche startet auch ohne Netz; eine laufende Fahrt bleibt am Handy gespeichert.
  Neue Routen brauchen Internet.
- **Sicherheit:** Ohne Anmeldung ist nichts abrufbar (auch kein TomTom). Nach 8 falschen Passwörtern
  wird das Gerät 15 Minuten gesperrt. Verwende lange Passwörter.
- **HA Green muss laufen** – fällt am Hof Strom oder Internet aus, ist die Web-App unterwegs nicht
  erreichbar (eine bereits gestartete Fahrt läuft am Handy weiter).
- Fotos von Bestelllisten werden in dieser Version nicht gelesen – Excel, CSV und Text funktionieren.
