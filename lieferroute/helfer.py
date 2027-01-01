"""Odoo-Helfer der Fischgärtnerei.

Übernimmt seit 12/2026 die Logik, die vorher als Python-Code (Studio-Automatisierungen und
berechnete Felder) in Odoo lief – damit Odoo keine Codewartung verrechnet. Läuft als Hintergrund-
Thread im Lieferroute-Add-on und spricht Odoo nur über die Schnittstelle an.

Modus:
  probe  – In Odoo ist der alte Code noch aktiv. Der Helfer rechnet mit und merkt sich Abweichungen,
           schreibt aber nichts (Kontrolle, ob er gleich rechnet).
  aktiv  – Der alte Code ist entfernt. Der Helfer schreibt.
"""
import datetime, html, os, threading, time, traceback
from decimal import Decimal, ROUND_HALF_UP
from collections import deque

GASTRO, HANDEL, PARTNER, PRIVAT, EIGEN = 1, 4, 5, 2, 6          # Kontakt-Schlagwörter
FP_NETTO = 5                                                    # Steuerposition „Gastro/Handel netto“
PL_HANDEL, PL_HANDEL20 = 3, 6                                   # Preislisten Handel / Handel ab 20 Stück
HAELTER_PRODUKTE = (15, 121)                                    # Welsseite Natur (+ Variante)
AB_HOF = 26
POLL_S, VOLL_S = 20, 600
# Online-Shop: Stückprodukt im Shop → kg-Produkt für Büro, Hälterung und Rechnung
SHOP_KG = {110: 15, 111: 1, 112: 89, 113: 109}                  # roh, geräuchert, gebeizt, geräuchert mit Pfeffer
SHOP_GLAS = (102, 117)                                          # Bolognese, Räucheraufstrich: nur Stückzahl übernehmen
SHOP_VERSAND, SHOP_AB_HOF = 27, 38                              # alle anderen Shop-Lieferarten sind Abholung im Laden
SHOP_LADEN_REF = "Abholung für"                                 # setzt Odoo, sobald der Laden als Kunde eingetragen ist
SHOP_WARTEN_MIN = 10                                            # Kunde soll seine Bestellseite noch unverändert sehen
ETIKETT_PRIVAT = "2 - Ab-Hof-Preis brutto"
TAGE = ["montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag"]
VERWECHSLUNG = {'8': '3', '3': '8', '0': '8', '6': '8', '5': '6', '1': '7', '7': '1'}

LINE_CALC = ["x_verpackung", "x_pack_anzahl", "x_packbereich", "x_pk_eis", "x_pk_fehlt", "x_pk_fuenf", "x_pk_glas",
             "x_pk_mit", "x_pk_ohne", "x_pk_vier", "x_studio_haelter_filets", "x_studio_haelter_fische",
             "x_studio_betrag_nach_gewicht", "x_waagengruppe"]
ORDER_CALC = ["x_liefer_adresse", "x_oeffnung", "x_schlachtwoche_id", "x_studio_summe_nach_gewicht", "x_route_pack"]
TERMIN_CALC = ["x_liefertag", "x_filets_bestellungen", "x_fische_bestellungen", "x_fische_gesamt", "x_fische_haeltern"]


def _r2(x):
    """Kaufmännisch auf Cent runden (wie Odoo)."""
    return float(Decimal(repr(float(x or 0))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _id(v):
    return v[0] if isinstance(v, (list, tuple)) and v else (v or False)


def _d(s):
    return datetime.date.fromisoformat(s[:10]) if s else None


def _gleich(a, b):
    if isinstance(a, (list, tuple)):
        a = _id(a)
    if isinstance(b, (list, tuple)):
        b = _id(b)
    if isinstance(a, float) or isinstance(b, float):
        try:
            return abs(float(a or 0) - float(b or 0)) < 0.0005
        except (TypeError, ValueError):
            return False
    return (a or False) == (b or False)


class Helfer:
    def __init__(self, get_client, lock):
        self.get_client, self.lock = get_client, lock
        self.modus = "start"
        self.wm = {}
        self.letzter_voll = 0
        self._erinnerung_datei = os.path.join(os.environ.get("DATA_DIR", "/data"), "helfer_erinnerung.txt")
        try:
            with open(self._erinnerung_datei) as f:
                self.letzte_erinnerung = f.read().strip()
        except OSError:      # erster Start: heute nicht (noch einmal) verschicken
            self.letzte_erinnerung = datetime.date.today().isoformat()
            self._erinnerung_merken()
        self.log = deque(maxlen=200)
        self.diffs = deque(maxlen=400)
        self.fehler = ""
        self.letzter_lauf = ""
        self.zaehler = {"geschrieben": 0, "abweichungen": 0}
        self._felder = {}
        self._modus_ts = 0
        self._staffel_hinweis = set()
        self._shop_gemeldet = set()

    def _erinnerung_merken(self):
        try:
            with open(self._erinnerung_datei, "w") as f:
                f.write(self.letzte_erinnerung)
        except OSError:
            pass

    # ---------- Grundlagen ----------
    def c(self, model, method, **kw):
        client, _ = self.get_client()
        with self.lock:
            return client.call(model, method, **kw)

    def notiz(self, text):
        self.log.appendleft(time.strftime("%d.%m. %H:%M:%S ") + text)

    def felder(self, model):
        """Felder, die der Helfer kennen darf – verknüpfte Felder (related) zählen nicht dazu,
        weil ein Schreiben darauf den verknüpften Datensatz (z. B. den Kontakt) ändern würde."""
        if model not in self._felder:
            fg = self.c(model, "fields_get", attributes=["type", "related"]) or {}
            self._felder[model] = {n for n, f in fg.items() if not (f or {}).get("related")}
        return self._felder[model]

    def pruefe_modus(self):
        if time.time() - self._modus_ts < 300 and self.modus in ("probe", "aktiv"):
            return
        r = self.c("ir.model.fields", "search_read", domain=[["model", "=", "sale.order.line"], ["name", "=", "x_verpackung"]],
                   fields=["compute"], limit=1)
        alt = self.modus
        self.modus = "probe" if (r and (r[0].get("compute") or "").strip()) else "aktiv"
        self._felder = {}
        self._modus_ts = time.time()
        if alt != self.modus:
            self.notiz("Modus: " + self.modus)

    def schreib(self, model, rid, vals, alt=None):
        """Schreibt nur geänderte Werte. Im Probelauf werden Abweichungen nur gemerkt."""
        erlaubt = self.felder(model)
        vals = {k: v for k, v in vals.items() if k in erlaubt}
        if alt is not None:
            vals = {k: v for k, v in vals.items() if not _gleich(alt.get(k), v)}
        if not vals:
            return False
        if self.modus != "aktiv":
            self.zaehler["abweichungen"] += 1
            self.diffs.appendleft({"zeit": time.strftime("%d.%m. %H:%M"), "model": model, "id": rid,
                                   "neu": vals, "alt": {k: (alt or {}).get(k) for k in vals}})
            return False
        self.c(model, "write", ids=[rid], vals=vals)
        self.zaehler["geschrieben"] += 1
        return True

    def aktion(self, text, fn):
        """Aktionen mit Folgen (bestätigen, kopieren, löschen, Mail) nur im aktiven Modus."""
        if self.modus != "aktiv":
            self.notiz("Probe: würde " + text)
            return None
        r = fn()
        self.notiz(text)
        return r

    def geaendert(self, model, domain=None, fields=("id",)):
        wm = self.wm.get(model)
        if not wm:      # erster Lauf: nur merken, den Rest erledigt der volle Durchlauf
            self.wm[model] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
            return []
        dom = list(domain or []) + [["write_date", ">=", wm]]
        rs = self.c(model, "search_read", domain=dom, fields=list(fields) + ["write_date"], order="write_date")
        if rs:
            self.wm[model] = max(r["write_date"] for r in rs)
        return rs

    # ---------- Stammdaten ----------
    def produkte(self, pids):
        pids = sorted({p for p in pids if p})
        if not pids:
            return {}
        pp = self.c("product.product", "read", ids=pids, fields=["product_tmpl_id", "uom_id", "barcode", "type"])
        tids = sorted({_id(p["product_tmpl_id"]) for p in pp})
        tf = ["name", "x_studio_stuckgewicht_kg", "list_price"] + [f for f in ("x_studio_arbeitsschritt", "x_waage_artikelnr")
                                                                   if f in self.felder("product.template")]
        tm = {t["id"]: t for t in self.c("product.template", "read", ids=tids, fields=tf)}
        uids = sorted({_id(p["uom_id"]) for p in pp})
        um = {u["id"]: u["name"] for u in self.c("uom.uom", "read", ids=uids, fields=["name"])}
        out = {}
        for p in pp:
            t = tm.get(_id(p["product_tmpl_id"]), {})
            out[p["id"]] = {"tmpl": t.get("id"), "name": t.get("name") or "", "gewicht": t.get("x_studio_stuckgewicht_kg") or 0.0,
                            "uom": _id(p["uom_id"]), "uom_name": (um.get(_id(p["uom_id"])) or "").lower(),
                            "schritt": t.get("x_studio_arbeitsschritt") or "", "preis": t.get("list_price") or 0.0,
                            "typ": p.get("type") or ""}
        return out

    def kontakte(self, pids):
        pids = sorted({p for p in pids if p})
        if not pids:
            return {}
        pf = self.felder("res.partner")
        f = ["commercial_partner_id", "category_id", "street", "zip", "city", "property_delivery_carrier_id"] + \
            [x for x in ["x_studio_waagenetikett", "x_kundengruppe"] + ["x_studio_offnungszeit_" + t for t in TAGE] if x in pf]
        ps = {p["id"]: p for p in self.c("res.partner", "read", ids=pids, fields=f)}
        com = sorted({_id(p["commercial_partner_id"]) for p in ps.values()} - set(ps))
        if com:
            ps.update({p["id"]: p for p in self.c("res.partner", "read", ids=com, fields=f)})
        return ps

    def termine(self):
        tf = self.felder("x_schlachttermin")
        f = ["x_name", "x_datum", "x_zusatztermin"] + [x for x in ["x_liefertag_manuell", "x_vorrat_raeuchern", "x_vorrat_beizen",
                                                                   "x_kopien_erstellt"] + TERMIN_CALC if x in tf]
        return self.c("x_schlachttermin", "search_read", domain=[], fields=f, order="x_datum")

    # ---------- Berechnungen (aus dem früheren Odoo-Code übertragen) ----------
    @staticmethod
    def kundengruppe(ids):
        return '1_handel' if HANDEL in ids else ('2_gastro' if GASTRO in ids else ('3_partner' if PARTNER in ids else
                ('4_privat' if PRIVAT in ids else ('5_eigen' if EIGEN in ids else False))))

    def zeile_rechnen(self, l, prod, gruppe, etikett):
        p = l.get("product_id") and prod.get(_id(l["product_id"]))
        v = False
        leer = not l.get("x_studio_stuck") and not l.get("product_uom_qty")      # auf 0 gesetzt: nichts zu packen
        if p and not l.get("display_type") and not leer and p.get("typ") != "service":      # Versand, Abholung, Gutschein: nichts zu packen
            art = l.get("x_studio_packungsart")
            if not p["gewicht"]:
                v = '6_glas'
            elif art == 'auf Eis':
                v = '5_eis'
            elif art == '4er':
                v = '3_vier'
            elif art == '5er':
                v = '4_fuenf'
            elif art == '10er':
                v = '7_zehn'
            elif art == 'einzeln':
                v = '2_ohne' if gruppe == '2_gastro' else '1_mit'
            else:
                v = '9_fehlt'
        n = 0.0
        if p and not l.get("display_type") and v:
            kg = l.get("product_uom_qty") or 0.0
            if l.get("x_studio_stuck"):
                filets = float(l["x_studio_stuck"])
            elif _id(l["product_id"]) in HAELTER_PRODUKTE:
                filets = kg * 4.0
            elif p["gewicht"]:
                filets = kg / p["gewicht"]
            else:
                filets = kg
            filets = float(int(filets + 0.5))
            if v in ('5_eis', '3_vier', '4_fuenf'):
                n = kg
            elif v == '6_glas':
                n = float(l.get("x_studio_stuck") or kg)
            else:
                n = filets
        s = (p["schritt"] if p else "")[:1]
        if not v:
            bereich = False
        elif v == '6_glas':
            bereich = '2_glas'
        elif v == '7_zehn':
            bereich = '5_vorrat'
        elif s == '2':
            bereich = '3_raeucher'
        elif s == '3':
            bereich = '4_gebeizt'
        else:
            bereich = '1_vak'
        hf = 0.0
        if not l.get("display_type") and l.get("product_id") and _id(l["product_id"]) in HAELTER_PRODUKTE:
            hf = float(l["x_studio_stuck"]) if l.get("x_studio_stuck") else (l.get("product_uom_qty") or 0.0) * 4.0
        return {"x_verpackung": v, "x_pack_anzahl": n, "x_packbereich": bereich,
                "x_pk_eis": n if v == '5_eis' else 0.0, "x_pk_fehlt": n if v == '9_fehlt' else 0.0,
                "x_pk_fuenf": n if v == '4_fuenf' else 0.0, "x_pk_glas": n if v == '6_glas' else 0.0,
                "x_pk_mit": n if v in ('1_mit', '6_glas') else 0.0, "x_pk_ohne": n if v in ('2_ohne', '7_zehn') else 0.0,
                "x_pk_vier": n if v == '3_vier' else 0.0,
                "x_studio_haelter_filets": hf, "x_studio_haelter_fische": hf / 2.0,
                "x_studio_betrag_nach_gewicht": _r2((l.get("qty_delivered") or 0.0) * (l.get("price_unit") or 0.0)),
                "x_waagengruppe": etikett or ''}

    # ---------- Aufträge ----------
    def auftraege(self, ids, neu_seit=None, ts=None):
        if not ids:
            return
        sof, solf = self.felder("sale.order"), self.felder("sale.order.line")
        of = ["state", "partner_id", "partner_shipping_id", "pricelist_id", "fiscal_position_id", "carrier_id", "order_line",
              "commitment_date", "create_uid", "create_date", "website_id"] + \
             [f for f in ["x_liefertag", "x_studio_vorlage", "x_oeffnung_einmalig"] + ORDER_CALC if f in sof]
        orders = self.c("sale.order", "read", ids=list(ids), fields=of)
        lids = [i for o in orders for i in o["order_line"]]
        lf = ["order_id", "product_id", "product_uom_id", "product_uom_qty", "display_type", "qty_delivered", "price_unit",
              "qty_invoiced"] + [f for f in ["x_studio_stuck", "x_studio_packungsart"] + LINE_CALC if f in solf]
        lines = {l["id"]: l for l in (self.c("sale.order.line", "read", ids=lids, fields=lf) if lids else [])}
        prod = self.produkte([_id(l["product_id"]) for l in lines.values()])
        kont = self.kontakte([_id(o["partner_id"]) for o in orders] + [_id(o["partner_shipping_id"]) for o in orders])
        for o in orders:
            try:
                self._auftrag(o, lines, prod, kont, sof, solf, neu_seit, termine_fn=lambda: ts or [])
            except Exception as e:
                self.notiz(f"Fehler bei Auftrag {o['id']}: {e}")

    @staticmethod
    def aktuell(o):
        """Nur aktuelle Aufträge bearbeiten – alte, gelieferte Aufträge bleiben unangetastet."""
        heute = datetime.date.today()
        lt = _d(o.get("x_liefertag"))
        cd = _d(o.get("create_date"))
        if lt and lt >= heute - datetime.timedelta(days=14):
            return True
        if cd and cd >= heute - datetime.timedelta(days=14):
            return True
        return o.get("state") in ("draft", "sent") and bool(cd) and cd >= heute - datetime.timedelta(days=60)

    def _auftrag(self, o, lines, prod, kont, sof, solf, neu_seit, termine_fn):
        if not self.aktuell(o):
            return
        pa = kont.get(_id(o["partner_id"]), {})
        com = kont.get(_id(pa.get("commercial_partner_id")), pa)
        kat = set(pa.get("category_id") or []) | set(com.get("category_id") or [])
        gruppe = com.get("x_kundengruppe") or self.kundengruppe(list(com.get("category_id") or []))
        etikett = com.get("x_studio_waagenetikett") or ''
        aktiv = o["state"] in ("draft", "sent", "sale")
        ols = [lines[i] for i in o["order_line"] if i in lines]
        # 1) Stück → kg (früher „Menge aus Stück berechnen“)  2) Packungsart „einzeln“ (außer Gastro)
        if aktiv:
            for l in ols:
                p = l.get("product_id") and prod.get(_id(l["product_id"]))
                if not p:
                    continue
                vals = {}
                if l.get("x_studio_stuck") and _id(l["product_uom_id"]) == p["uom"]:
                    menge = None
                    if p["gewicht"]:
                        menge = l["x_studio_stuck"] * p["gewicht"]
                    elif p["uom_name"] != "kg":
                        menge = float(l["x_studio_stuck"])
                    if menge is not None and abs((l["product_uom_qty"] or 0) - menge) > 0.0005:
                        vals["product_uom_qty"] = menge
                if "x_studio_packungsart" in solf and p["gewicht"] and not l.get("x_studio_packungsart") and GASTRO not in kat:
                    vals["x_studio_packungsart"] = "einzeln"
                if vals and self.schreib("sale.order.line", l["id"], vals, l):
                    l.update(vals)
        # 3) Liefermethode vom Kunden, 4) Staffel Handel ab 20 Stück
        if o["state"] in ("draft", "sent") and not o.get("carrier_id") and _id(pa.get("property_delivery_carrier_id")):
            self.schreib("sale.order", o["id"], {"carrier_id": _id(pa["property_delivery_carrier_id"])}, o)
        if aktiv and _id(o.get("pricelist_id")) in (PL_HANDEL, PL_HANDEL20):
            stueck = sum(l.get("x_studio_stuck") or 0 for l in ols if l.get("product_id") and prod.get(_id(l["product_id"]), {}).get("gewicht"))
            ziel = PL_HANDEL20 if stueck >= 20 else PL_HANDEL
            if _id(o["pricelist_id"]) != ziel:
                name = "Handel ab 20 Stück" if ziel == PL_HANDEL20 else "Handel"
                if o["state"] == "sale":      # Odoo sperrt die Preisliste nach dem Bestätigen
                    self.staffel_hinweis(o["id"], name)
                else:
                    try:
                        if self.schreib("sale.order", o["id"], {"pricelist_id": ziel}, o):
                            self.c("sale.order", "action_update_prices", ids=[o["id"]])
                            self.notiz(f"Staffel: Auftrag {o['id']} → Preisliste {name}")
                    except Exception as e:      # Rest des Auftrags trotzdem ausfüllen
                        self.notiz(f"Staffel bei Auftrag {o['id']} nicht möglich: {e}")
        lt = _d(o.get("x_liefertag"))
        neu = bool(neu_seit and (o.get("create_date") or "") >= neu_seit)
        # 5) Ab Hof: Abholung einen Tag nach Liefertag (nur bei neuen Aufträgen)
        if neu and _id(o.get("carrier_id")) == AB_HOF and lt and not o.get("x_studio_vorlage") and o["state"] not in ("cancel", "done"):
            if any(_d(t.get("x_liefertag")) == lt for t in termine_fn()):
                lt = lt + datetime.timedelta(days=1)
                self.schreib("sale.order", o["id"], {"x_liefertag": lt.isoformat()}, o)
        # 6) Lieferdatum aus Liefertermin
        if lt:
            cd = lt.isoformat() + " 11:00:00"
            if (o.get("commitment_date") or "")[:19] != cd:
                self.schreib("sale.order", o["id"], {"commitment_date": cd})
        # 7) Liefertermin als persönlicher Vorschlag (neue Aufträge)
        if neu and lt and _id(o.get("create_uid")) and not o.get("website_id"):
            self.aktion(f"Liefertermin-Vorschlag {lt} für Benutzer {_id(o['create_uid'])}",
                        lambda: self.c("ir.default", "set", model_name="sale.order", field_name="x_liefertag",
                                       value=str(lt), user_id=_id(o["create_uid"])))
        # Felder am Auftrag
        if any(f in sof for f in ORDER_CALC):
            sh = kont.get(_id(o["partner_shipping_id"]), {})
            vals = {}
            if "x_liefer_adresse" in sof:
                ort = " ".join(t for t in [sh.get("zip"), sh.get("city")] if t)
                vals["x_liefer_adresse"] = ", ".join(t for t in [sh.get("street"), ort] if t)
            if "x_route_pack" in sof:      # Gruppe in der Kommissionierung: Versand und Ab Hof nach Auftrag, sonst Route vom Kontakt
                art = _id(o.get("carrier_id"))
                vals["x_route_pack"] = (SHOP_VERSAND if art == SHOP_VERSAND else AB_HOF if art in (AB_HOF, SHOP_AB_HOF)
                                        else _id(sh.get("property_delivery_carrier_id")))
            if "x_oeffnung" in sof:
                v = o.get("x_oeffnung_einmalig") or ""
                if not v and lt and sh:
                    v = sh.get("x_studio_offnungszeit_" + TAGE[lt.weekday()]) or ""
                vals["x_oeffnung"] = v
            if "x_schlachtwoche_id" in sof:
                vals["x_schlachtwoche_id"] = (self.termin_zu(lt, termine_fn()) or {}).get("id", False)
            if "x_studio_summe_nach_gewicht" in sof:
                vals["x_studio_summe_nach_gewicht"] = _r2(sum(_r2((l.get("qty_delivered") or 0.0) * (l.get("price_unit") or 0.0))
                                                             for l in ols if not l.get("display_type")))
            vals = {k: v for k, v in vals.items() if k in sof}
            self.schreib("sale.order", o["id"], vals, o)
        # Felder an den Zeilen (Packliste, Hälterung, Betrag nach Gewicht, Waagengruppe)
        for l in ols:
            vals = {k: v for k, v in self.zeile_rechnen(l, prod, gruppe, etikett).items() if k in solf}
            self.schreib("sale.order.line", l["id"], vals, l)

    @staticmethod
    def termin_zu(lt, ts):
        """Schlachttermin zu einem Liefertag: Lieferung am selben Tag oder bis zu 3 Tage davor (Ab Hof holt später ab)."""
        for t in sorted(ts, key=lambda x: x.get("x_liefertag") or "", reverse=True):
            tl = _d(t.get("x_liefertag"))
            if lt and tl and lt - datetime.timedelta(days=3) <= tl <= lt:
                return t
        return None

    def staffel_hinweis(self, oid, name):
        """Interne Notiz am Auftrag, nur einmal je Auftrag und Preisliste (auch nach einem Neustart)."""
        if (oid, name) in self._staffel_hinweis:
            return
        try:
            text = f"Preisliste passt nicht zur Stückzahl: Es gilt „{name}“."
            if self.modus == "aktiv" and not self.c("mail.message", "search_count", domain=[
                    ["model", "=", "sale.order"], ["res_id", "=", oid], ["body", "ilike", f"Es gilt „{name}“"]]):
                self.c("sale.order", "message_post", ids=[oid], message_type="comment", subtype_xmlid="mail.mt_note",
                       body=text + " Der Auftrag ist schon bestätigt, Odoo erlaubt keine automatische Umstellung. Bitte Preise prüfen.")
                self.notiz(f"Auftrag {oid}: {text} Schon bestätigt, bitte Preise prüfen")
            self._staffel_hinweis.add((oid, name))
        except Exception as e:
            self.notiz(f"Hinweis bei Auftrag {oid} nicht möglich: {e}")

    # ---------- Schlachttermine, Vorlagen ----------
    def schlachttermine(self, vorlagen=False):
        tf = self.felder("x_schlachttermin")
        ts = self.termine()
        # Liefertag (Donnerstag nach der Schlachtung, außer manuell) und Name
        for t in ts:
            d = _d(t.get("x_datum"))
            vals = {}
            if "x_liefertag" in tf and not t.get("x_liefertag"):      # nur Vorschlag, wenn leer – sonst gilt die Eingabe
                if t.get("x_liefertag_manuell"):
                    vals["x_liefertag"] = t["x_liefertag_manuell"]
                elif d:
                    vals["x_liefertag"] = (d + datetime.timedelta(days=(3 - d.weekday()) % 7 or 7)).isoformat()
                else:
                    vals["x_liefertag"] = False
            if d:
                n = "Schlachtung " + d.strftime("%d.%m.%Y") + (" (Zusatz)" if t.get("x_zusatztermin") else "")
                if not (t.get("x_name") or "").startswith(n):      # bestehenden Namen (z. B. mit Zusatz) behalten
                    vals["x_name"] = n
            if self.schreib("x_schlachttermin", t["id"], vals, t):
                t.update(vals)
            elif self.modus != "aktiv":
                t.update(vals)
        # Hälterung je Termin
        heute = datetime.date.today()      # vergangene Termine bleiben, wie sie sind
        tage = sorted({t["x_liefertag"][:10] for t in ts if t.get("x_liefertag") and _d(t["x_liefertag"]) >= heute})
        if tage:
            bis = (_d(tage[-1]) + datetime.timedelta(days=3)).isoformat()
            sof = self.felder("sale.order")
            dom = [["order_id.state", "in", ["draft", "sent", "sale"]], ["order_id.x_liefertag", ">=", tage[0]],
                   ["order_id.x_liefertag", "<=", bis],
                   ["product_id", "in", list(HAELTER_PRODUKTE)]]
            if "x_studio_vorlage" in sof:
                dom.append(["order_id.x_studio_vorlage", "=", False])
            ls = self.c("sale.order.line", "search_read", domain=dom,
                        fields=["order_id", "product_uom_qty", "x_studio_stuck", "display_type"])
            oids = sorted({_id(l["order_id"]) for l in ls})
            ot = {o["id"]: o["x_liefertag"] for o in (self.c("sale.order", "read", ids=oids, fields=["x_liefertag"]) if oids else [])}
            summe = {}
            for l in ls:
                if l.get("display_type"):
                    continue
                v = float(l["x_studio_stuck"]) if l.get("x_studio_stuck") else (l.get("product_uom_qty") or 0.0) * 4.0
                k = (self.termin_zu(_d(ot.get(_id(l["order_id"]))), ts) or {}).get("id")
                summe[k] = summe.get(k, 0.0) + v
            for t in ts:
                if (t.get("x_liefertag") or "")[:10] not in tage:
                    continue
                fb = summe.get(t["id"], 0.0)
                rv, bv = t.get("x_vorrat_raeuchern") or 0, t.get("x_vorrat_beizen") or 0
                vals = {"x_filets_bestellungen": fb, "x_fische_bestellungen": fb / 2.0,
                        "x_fische_gesamt": (fb + rv + bv) / 2.0,
                        "x_fische_haeltern": (int(round(fb + rv + bv)) + 1) // 2}
                self.schreib("x_schlachttermin", t["id"], {k: v for k, v in vals.items() if k in tf}, t)
        if vorlagen:
            self.vorlagen(ts)
        return ts

    def vorlagen(self, ts):
        sof = self.felder("sale.order")
        if not {"x_studio_vorlage", "x_wiederholung", "x_aus_vorlage_id", "x_schlachttermin_id"} <= sof:
            return
        heute = datetime.date.today()
        for t in ts:
            d = _d(t.get("x_datum"))
            if not d or t.get("x_zusatztermin") or not (heute <= d <= heute + datetime.timedelta(days=6)):
                continue
            nr = sum(1 for x in ts if not x.get("x_zusatztermin") and _d(x.get("x_datum")) and d.replace(day=1) <= _d(x["x_datum"]) <= d)
            arten = ["jeder"] + (["erster"] if nr == 1 else ["zweiter"] if nr == 2 else [])
            vs = self.c("sale.order", "search_read", domain=[["x_studio_vorlage", "=", True], ["x_wiederholung", "in", arten]],
                        fields=["name"], context={"active_test": False})
            for v in vs:
                if self.c("sale.order", "search_count", domain=[["x_aus_vorlage_id", "=", v["id"]], ["x_schlachttermin_id", "=", t["id"]]]):
                    continue
                self.aktion(f"Vorlage {v['name']} für {t.get('x_name')} kopiert",
                            lambda v=v: self.c("sale.order", "copy", ids=[v["id"]],
                                               default={"x_studio_vorlage": False, "x_wiederholung": False, "x_aus_vorlage_id": v["id"],
                                                        "x_schlachttermin_id": t["id"], "x_liefertag": t.get("x_liefertag")}))
            if "x_kopien_erstellt" in self.felder("x_schlachttermin") and not t.get("x_kopien_erstellt"):
                self.schreib("x_schlachttermin", t["id"], {"x_kopien_erstellt": True})

    # ---------- Online-Shop ----------
    def shop(self):
        """Shop-Bestellungen (Angebot gesendet) von Stück auf die kg-Produkte umstellen, damit das Büro nur noch bestätigt."""
        alle = list(SHOP_KG) + list(SHOP_GLAS)
        heute = datetime.date.today().isoformat()
        os_ = self.c("sale.order", "search_read",
                     domain=[["website_id", "!=", False], ["state", "in", ["sent", "sale"]], ["x_liefertag", ">=", heute],
                             ["order_line.product_id", "in", alle]],
                     fields=["name", "state", "partner_id", "carrier_id", "client_order_ref", "order_line", "write_date"])
        if not os_:
            return
        ls = self.c("sale.order.line", "search_read",
                    domain=[["order_id", "in", [o["id"] for o in os_]], ["product_id", "in", alle]],
                    fields=["order_id", "product_id", "product_uom_qty", "x_studio_stuck"])
        offen = {}
        for l in ls:
            if (l.get("product_uom_qty") or 0) > 0 and (_id(l["product_id"]) in SHOP_KG or not l.get("x_studio_stuck")):
                offen.setdefault(_id(l["order_id"]), []).append(l)
        if not offen:
            return
        prod = self.produkte(list(SHOP_KG.values()))
        for o in os_:
            if o["id"] not in offen:
                continue
            try:
                self._shop_auftrag(o, offen[o["id"]], prod)
            except Exception as e:
                self.notiz(f"Shop-Bestellung {o['name']} nicht umgerechnet: {e}")

    def _shop_auftrag(self, o, zeilen, prod):
        if o["state"] == "sale":      # schon bestätigt (z. B. ganz mit Geschenkkarte bezahlt): Produkt lässt sich nicht mehr tauschen
            if any(_id(l["product_id"]) in SHOP_KG for l in zeilen):
                self._shop_hinweis(o)
            return
        art = _id(o.get("carrier_id"))
        laden = art not in (SHOP_VERSAND, SHOP_AB_HOF)
        if laden:
            if not (o.get("client_order_ref") or "").startswith(SHOP_LADEN_REF):
                return      # Odoo trägt den Laden erst ein
        else:
            grenze = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - SHOP_WARTEN_MIN * 60))
            if o["write_date"] > grenze:
                return
        for l in zeilen:      # erst prüfen, dann schreiben – keine halb umgerechneten Aufträge
            ziel = SHOP_KG.get(_id(l["product_id"]))
            if ziel and not (prod.get(ziel) or {}).get("gewicht"):
                raise ValueError(f"beim Produkt {ziel} fehlt das Stückgewicht")
        if self.modus != "aktiv":
            self.notiz(f"Probe: würde Shop-Bestellung {o['name']} in kg umrechnen")
            return
        if laden:      # Gläser auf den Handelspreis bringen; die kg-Produkte holen sich den Preis beim Tausch
            self.c("sale.order", "action_update_prices", ids=[o["id"]])
        else:
            self._shop_kunde(_id(o["partner_id"]))
        for l in sorted(zeilen, key=lambda x: _id(x["product_id"]) in SHOP_GLAS):
            n = float(l["product_uom_qty"])
            ziel = SHOP_KG.get(_id(l["product_id"]))
            if ziel:
                self.c("sale.order.line", "write", ids=[l["id"]], vals={
                    "product_id": ziel, "product_uom_id": prod[ziel]["uom"], "product_uom_qty": round(n * prod[ziel]["gewicht"], 3),
                    "x_studio_stuck": n, "x_studio_packungsart": "einzeln"})
            else:
                self.c("sale.order.line", "write", ids=[l["id"]], vals={"x_studio_stuck": n})
        self.zaehler["geschrieben"] += len(zeilen)
        self.notiz(f"Shop-Bestellung {o['name']} in kg umgerechnet")
        self.c("sale.order", "message_post", ids=[o["id"]], message_type="comment", subtype_xmlid="mail.mt_note",
               body="Shop-Bestellung ist in kg umgerechnet und kann bestätigt werden.")

    def _shop_kunde(self, pid):
        """Neue Kunden aus dem Shop als Privat kennzeichnen (bestehende Kennzeichnungen bleiben)."""
        pa = self.c("res.partner", "read", ids=[pid], fields=["category_id", "commercial_partner_id", "x_studio_waagenetikett"])[0]
        com = _id(pa.get("commercial_partner_id"))
        if com and com != pid:
            pa = self.c("res.partner", "read", ids=[com], fields=["category_id", "x_studio_waagenetikett"])[0]
        if set(pa.get("category_id") or []) & {GASTRO, HANDEL, PARTNER, PRIVAT, EIGEN}:
            return
        vals = {"category_id": [[4, PRIVAT, 0]]}
        if not pa.get("x_studio_waagenetikett"):
            vals["x_studio_waagenetikett"] = ETIKETT_PRIVAT
        self.c("res.partner", "write", ids=[pa["id"]], vals=vals)
        self.notiz(f"Shop-Kunde {pa['id']} als Privat gekennzeichnet")

    def _shop_hinweis(self, o):
        if o["id"] in self._shop_gemeldet:
            return
        text = "Shop-Bestellung ist schon bestätigt, aber noch in Stück"
        if self.modus == "aktiv" and not self.c("mail.message", "search_count", domain=[
                ["model", "=", "sale.order"], ["res_id", "=", o["id"]], ["body", "ilike", text]]):
            self.c("sale.order", "message_post", ids=[o["id"]], message_type="comment", subtype_xmlid="mail.mt_note",
                   body=text + ". Sie fehlt in der Hälterung. Bitte stornieren, auf Angebot setzen und senden, dann rechnet der Helfer um.")
            self.notiz(f"{o['name']}: {text}")
        self._shop_gemeldet.add(o["id"])

    # ---------- Sperren und Sammelbestätigung ----------
    def sperren(self):
        sof = self.felder("sale.order")
        if "x_studio_vorlage" in sof:
            for o in self.c("sale.order", "search_read", domain=[["x_studio_vorlage", "=", True], ["state", "=", "sale"]], fields=["name"]):
                def zurueck(o=o):
                    self.c("sale.order", "action_cancel", ids=[o["id"]], context={"disable_cancel_warning": True})
                    self.c("sale.order", "action_draft", ids=[o["id"]])
                    self.c("sale.order", "message_post", ids=[o["id"]], message_type="comment", subtype_xmlid="mail.mt_note",
                           body="Vorlage wurde bestätigt – automatisch wieder auf Angebot gesetzt. Vorlagen nicht bestätigen, sondern kopieren.")
                self.aktion(f"Vorlage {o['name']} zurück auf Angebot", zurueck)
        if "x_keine_rechnung" in self.felder("res.partner"):
            for m in self.c("account.move", "search_read", domain=[["move_type", "=", "out_invoice"], ["state", "=", "draft"],
                                                                     ["partner_id.x_keine_rechnung", "=", True]],
                            fields=["name", "partner_id", "invoice_origin"]):
                self.aktion(f"Rechnungsentwurf für {_id(m['partner_id']) and m['partner_id'][1]} gelöscht (Keine Rechnung)",
                            lambda m=m: self.c("account.move", "unlink", ids=[m["id"]]))
        if "x_bestaetigen" in sof:
            for o in self.c("sale.order", "search_read", domain=[["x_bestaetigen", "=", True]],
                            fields=["name", "state", "partner_shipping_id"] + (["x_studio_vorlage"] if "x_studio_vorlage" in sof else [])):
                self.schreib("sale.order", o["id"], {"x_bestaetigen": False})
                if o["state"] not in ("draft", "sent") or o.get("x_studio_vorlage"):
                    continue
                sh = self.c("res.partner", "read", ids=[_id(o["partner_shipping_id"])], fields=["property_stock_customer"])
                loc = _id(sh[0].get("property_stock_customer")) if sh else False
                usage = self.c("stock.location", "read", ids=[loc], fields=["usage"])[0]["usage"] if loc else ""
                if usage != "customer":
                    self.aktion(f"{o['name']} NICHT bestätigt – Lagerort beim Kunden steht nicht auf Kunden",
                                lambda o=o: self.c("sale.order", "message_post", ids=[o["id"]], message_type="comment",
                                                   subtype_xmlid="mail.mt_note",
                                                   body="Nicht bestätigt: beim Kunden steht der Lagerort nicht auf „Kunden“."))
                    continue
                self.aktion(f"{o['name']} bestätigt", lambda o=o: self.c("sale.order", "action_confirm", ids=[o["id"]]))

    # ---------- Lieferscheine, Pickerl ----------
    def pickerl_lesen(self, roh):
        code = "".join(ch for ch in (roh or "") if ch.isdigit())
        gelesen, kand = code, []
        if len(code) == 13:
            varianten = [code] + [code[:i] + nz + code[i + 1:] for i in range(13) for nz in VERWECHSLUNG.get(code[i], "")]
            for k in varianten:
                if k[:2] != "23":
                    continue
                s = sum(int(k[i]) * (3 if i % 2 else 1) for i in range(12))
                if (10 - s % 10) % 10 == int(k[12]):
                    if k == code:
                        kand = [k]
                        break
                    kand.append(k)
        if len(kand) != 1:
            raise ValueError("Pickerl-Code nicht erkannt: %s. Bitte nochmals scannen." % gelesen)
        return kand[0]

    def pickerl_scan(self, picking_id, roh):
        """Ein Waagenpickerl auf einen Lieferschein buchen. Gibt die neue Zeile zurück (Fehler als ValueError)."""
        code = self.pickerl_lesen(roh)
        artikel, betrag = code[2:7], int(code[7:12]) / 100.0
        tm = self.c("product.template", "search_read", domain=[["x_waage_artikelnr", "=", artikel]], fields=["name", "list_price"], limit=2)
        if len(tm) != 1:
            raise ValueError("Waagen-Artikelnummer %s ist in Odoo keinem Produkt eindeutig zugeordnet." % artikel)
        tmpl = tm[0]
        p = self.c("stock.picking", "read", ids=[picking_id], fields=["partner_id", "move_ids", "x_pickerl_log", "state"])[0]
        moves = self.c("stock.move", "read", ids=p["move_ids"], fields=["product_id", "state"])
        pids = [_id(m["product_id"]) for m in moves]
        pt = {x["id"]: _id(x["product_tmpl_id"]) for x in (self.c("product.product", "read", ids=pids, fields=["product_tmpl_id"]) if pids else [])}
        if not any(pt.get(_id(m["product_id"])) == tmpl["id"] and m["state"] not in ("done", "cancel") for m in moves):
            raise ValueError("%s steht nicht auf diesem Lieferschein." % tmpl["name"])
        kont = self.kontakte([_id(p["partner_id"])])
        pa = kont.get(_id(p["partner_id"]), {})
        etikett = kont.get(_id(pa.get("commercial_partner_id")), pa).get("x_studio_waagenetikett") or ""
        preis = tmpl["list_price"]
        wp = self.c("x_waagenpreis", "search_read", domain=[["x_produkt", "=", tmpl["id"]], ["x_etikettenart", "=", etikett or "1 - ohne Preis"]],
                    fields=["x_kilopreis"], limit=1)
        if wp:
            preis = wp[0]["x_kilopreis"]
        elif etikett and etikett[:1] not in ("1", "2"):
            raise ValueError("Für %s mit Etikettenart %s ist kein Waagen-Kilopreis hinterlegt." % (tmpl["name"], etikett))
        if not preis:
            raise ValueError("Kein Kilopreis für %s hinterlegt." % tmpl["name"])
        kg = round(betrag / preis, 3)
        zeile = "%s | %s | %s EUR / %s EUR/kg = %s kg" % (code, tmpl["name"], ("%.2f" % betrag).replace(".", ","),
                                                         ("%.2f" % preis).replace(".", ","), ("%.3f" % kg).replace(".", ","))
        log = zeile + "\n" + (p.get("x_pickerl_log") or "")
        self.c("stock.picking", "write", ids=[picking_id], vals={"x_pickerl_log": log, "x_pickerl_scan": False})
        self.pickerl_summen(picking_id, log)
        return zeile

    def pickerl_summen(self, picking_id, log=None):
        """Gewichte am Lieferschein aus der Pickerl-Liste neu rechnen (früher „Pickerl-Liste korrigiert“)."""
        p = self.c("stock.picking", "read", ids=[picking_id], fields=["move_ids", "x_pickerl_log"])[0]
        log = p.get("x_pickerl_log") if log is None else log
        summen = {}
        for zl in (log or "").split("\n"):
            teile = zl.split(" | ")
            if len(teile) >= 3 and "= " in zl:
                try:
                    kg = float(zl.split("= ")[-1].replace(" kg", "").replace(",", ".").strip())
                except ValueError:
                    continue
                a = summen.get(teile[1].strip(), [0.0, 0])
                summen[teile[1].strip()] = [a[0] + kg, a[1] + 1]
        moves = self.c("stock.move", "read", ids=p["move_ids"], fields=["product_id", "state", "x_gescannt_kg", "x_gescannt_stk", "quantity", "picked", "x_in_kiste"])
        prod = self.produkte([_id(m["product_id"]) for m in moves])
        for m in moves:
            if m["state"] in ("done", "cancel"):
                continue
            s = summen.get(prod.get(_id(m["product_id"]), {}).get("name"))
            if s:
                vals = {"x_gescannt_kg": round(s[0], 3), "x_gescannt_stk": s[1], "quantity": round(s[0], 3), "picked": True, "x_in_kiste": True}
            elif (m.get("x_gescannt_stk") or 0) > 0:
                vals = {"x_gescannt_kg": 0.0, "x_gescannt_stk": 0, "quantity": 0.0}
            else:
                continue
            vals = {k: v for k, v in vals.items() if not _gleich(m.get(k), v)}
            if vals:
                self.c("stock.move", "write", ids=[m["id"]], vals=vals)
        self.kiste([m["id"] for m in moves])

    def lieferscheine(self, ids):
        pf = self.felder("stock.picking")
        if not ids:
            return
        f = ["partner_id"] + [x for x in ("x_pickerl_scan", "x_waagengruppe") if x in pf]
        ps = self.c("stock.picking", "read", ids=list(ids), fields=f)
        kont = self.kontakte([_id(p["partner_id"]) for p in ps])
        for p in ps:
            if p.get("x_pickerl_scan") and self.modus == "aktiv":
                try:
                    self.notiz("Pickerl gebucht: " + self.pickerl_scan(p["id"], p["x_pickerl_scan"]))
                except ValueError as e:
                    self.c("stock.picking", "write", ids=[p["id"]], vals={"x_pickerl_scan": False})
                    self.c("stock.picking", "message_post", ids=[p["id"]], body=str(e), message_type="comment", subtype_xmlid="mail.mt_note")
                    self.notiz(str(e))
            if "x_waagengruppe" in pf:
                pa = kont.get(_id(p["partner_id"]), {})
                et = kont.get(_id(pa.get("commercial_partner_id")), pa).get("x_studio_waagenetikett") or ""
                self.schreib("stock.picking", p["id"], {"x_waagengruppe": et}, p)

    def kiste(self, move_ids):
        """„In der Kiste“ auf Kommissionierliste und Auftrag nachziehen."""
        if not move_ids or "x_in_kiste" not in self.felder("stock.move"):
            return
        ms = self.c("stock.move", "read", ids=list(move_ids), fields=["sale_line_id", "x_in_kiste", "picking_id"])
        sl = sorted({_id(m["sale_line_id"]) for m in ms if _id(m["sale_line_id"])})
        slv = {l["id"]: l for l in (self.c("sale.order.line", "read", ids=sl, fields=["x_in_kiste"]) if sl else [])}
        for m in ms:
            l = slv.get(_id(m["sale_line_id"]))
            if l is not None:
                self.schreib("sale.order.line", l["id"], {"x_in_kiste": m["x_in_kiste"]}, l)
        for pid in sorted({_id(m["picking_id"]) for m in ms if _id(m["picking_id"])}):
            p = self.c("stock.picking", "read", ids=[pid], fields=["move_ids", "sale_id"])[0]
            if not _id(p.get("sale_id")):
                continue
            alle = [x for x in self.c("stock.move", "read", ids=p["move_ids"], fields=["state", "x_in_kiste"]) if x["state"] != "cancel"]
            fertig = bool(alle) and all(x["x_in_kiste"] for x in alle)
            so = self.c("sale.order", "read", ids=[_id(p["sale_id"])], fields=["x_kiste_fertig"])[0]
            self.schreib("sale.order", so["id"], {"x_kiste_fertig": fertig}, so)

    def glaeser(self, move_ids):
        """Glas-Zeilen auf Lieferscheinen als kommissioniert vormerken (nur neue/geänderte Zeilen, wie früher)."""
        if not move_ids:
            return
        ms = self.c("stock.move", "search_read", domain=[["id", "in", list(move_ids)], ["picking_type_id.code", "=", "outgoing"],
                    ["product_id.product_tmpl_id.x_studio_arbeitsschritt", "=", "4 - Glas etikettieren"], ["picked", "=", False],
                    ["state", "in", ["confirmed", "waiting", "partially_available", "assigned"]]],
                    fields=["product_uom_qty", "quantity", "picked"])
        for m in ms:
            self.schreib("stock.move", m["id"], {"quantity": m["product_uom_qty"], "picked": True}, m)

    # ---------- Aufgaben ----------
    def aufgaben(self, erinnern):
        af = self.felder("mail.activity")
        acts = self.c("mail.activity", "search_read", domain=[["user_id", "!=", False]],
                      fields=["res_model", "res_id", "res_name", "summary", "activity_type_id", "date_deadline", "user_id"]
                      + (["x_kunde"] if "x_kunde" in af else []))
        kunde = {}
        for a in acts:
            k = (a["res_model"], a["res_id"])
            if k not in kunde:
                kunde[k] = False
                try:
                    if a["res_model"] and a["res_id"] and "partner_id" in self.felder(a["res_model"]):
                        r = self.c(a["res_model"], "read", ids=[a["res_id"]], fields=["partner_id"])
                        kunde[k] = r[0]["partner_id"][1] if r and r[0].get("partner_id") else False
                except Exception:
                    pass
            if "x_kunde" in af:
                self.schreib("mail.activity", a["id"], {"x_kunde": kunde[k]}, a)
        if not erinnern:
            return
        heute = datetime.date.today()
        faellig = [a for a in acts if _d(a["date_deadline"]) and _d(a["date_deadline"]) <= heute]
        for uid in sorted({_id(a["user_id"]) for a in faellig}):
            mine = sorted([a for a in faellig if _id(a["user_id"]) == uid], key=lambda a: a["date_deadline"])
            u = self.c("res.users", "read", ids=[uid], fields=["email", "name"])
            if not u or not u[0].get("email"):
                continue
            rows = []
            for a in mine:
                teile = [a.get("summary") or (a.get("activity_type_id") or [0, "Aufgabe"])[1]]
                if kunde.get((a["res_model"], a["res_id"])):
                    teile.append(kunde[(a["res_model"], a["res_id"])])
                if a.get("res_name"):
                    teile.append(a["res_name"])
                wann = "heute" if _d(a["date_deadline"]) == heute else "überfällig seit " + _d(a["date_deadline"]).strftime("%d.%m.")
                rows.append("<li>" + html.escape(" – ".join(teile)) + " <i>(" + wann + ")</i></li>")
            body = ("<p>Guten Morgen! Du hast heute %d offene Aufgabe(n):</p><ul>%s</ul>"
                    "<p>Alle Aufgaben findest du in Odoo beim Uhr-Symbol oben.</p>") % (len(mine), "".join(rows))

            def senden(u=u[0], body=body, n=len(mine)):
                mid = self.c("mail.mail", "create", vals_list=[{"subject": "Deine Aufgaben heute (%d)" % n, "body_html": body,
                                                               "email_to": u["email"], "auto_delete": True}])
                self.c("mail.mail", "send", ids=mid if isinstance(mid, list) else [mid])
            self.aktion(f"Aufgaben-Erinnerung an {u[0]['name']} ({len(mine)})", senden)

    # ---------- Ablauf ----------
    def lauf(self):
        self.pruefe_modus()
        voll = time.time() - self.letzter_voll > VOLL_S
        neu_seit = self.wm.get("sale.order")
        heute = datetime.date.today()
        ts = self.termine()
        try:      # eigener Schutz: ein Fehler im Shop darf die Wochenlisten nicht aufhalten
            self.shop()
        except Exception as e:
            self.notiz(f"Online-Shop: {e}")
        if voll:
            von = (heute - datetime.timedelta(days=14)).isoformat()
            neu60 = (heute - datetime.timedelta(days=60)).isoformat()
            ids = [o["id"] for o in self.c("sale.order", "search_read",
                                           domain=["|", ["x_liefertag", ">=", von], "&", ["state", "in", ["draft", "sent"]],
                                                   ["create_date", ">=", neu60]], fields=["id"])]
            self.auftraege(ids, neu_seit, ts)
        ch = self.geaendert("sale.order")
        chl = self.geaendert("sale.order.line", fields=("order_id",))
        ids = {o["id"] for o in ch} | {_id(l["order_id"]) for l in chl}
        if ids:
            self.auftraege(sorted(ids), neu_seit, ts)
        self.schlachttermine(vorlagen=voll)
        pk = self.geaendert("stock.picking", domain=[["picking_type_code", "=", "outgoing"]], fields=("id",))
        if voll:
            pk = self.c("stock.picking", "search_read", domain=[["picking_type_code", "=", "outgoing"], ["state", "not in", ["done", "cancel"]]], fields=["id"])
        self.lieferscheine([p["id"] for p in pk])
        mv = self.geaendert("stock.move", domain=[["picking_type_id.code", "=", "outgoing"]], fields=("id",))
        self.kiste([m["id"] for m in mv])
        self.glaeser([m["id"] for m in mv])
        self.sperren()
        jetzt = datetime.datetime.now()
        erinnern = jetzt.hour >= 6 and self.letzte_erinnerung != heute.isoformat()
        if voll or erinnern:
            self.aufgaben(erinnern)
            if erinnern:
                self.letzte_erinnerung = heute.isoformat()
                self._erinnerung_merken()
        if voll:
            self.letzter_voll = time.time()
        self.letzter_lauf = time.strftime("%d.%m. %H:%M:%S")

    def schleife(self):
        time.sleep(15)
        while True:
            try:
                client, c = self.get_client()
                if c.get("url") and c.get("key"):
                    self.lauf()
                    self.fehler = ""
                else:
                    self.modus = "aus"
            except Exception as e:
                self.fehler = str(e)[:300]
                self.notiz("Fehler: " + self.fehler)
                traceback.print_exc()
            time.sleep(POLL_S)

    def status(self):
        return {"modus": self.modus, "letzter_lauf": self.letzter_lauf, "fehler": self.fehler, "zaehler": self.zaehler,
                "log": list(self.log)[:60], "abweichungen": list(self.diffs)[:100]}

    def start(self):
        threading.Thread(target=self.schleife, daemon=True).start()

