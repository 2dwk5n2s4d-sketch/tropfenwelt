"""Odoo-Anbindung der Lieferroute.

Spricht die neue JSON-2-Schnittstelle (Odoo 19 und neuer) und fällt automatisch auf die
ältere JSON-RPC-Schnittstelle zurück (Odoo 18). Nur Python-Standardbibliothek.
"""
import re
import json, time, html, urllib.request, urllib.error


class OdooError(Exception):
    def __init__(self, msg, status=0):
        super().__init__(msg)
        self.msg, self.status = msg, status


class Odoo:
    def __init__(self, url, db, key, login="", timeout=45):
        self.url = (url or "").rstrip("/")
        self.db, self.key, self.login, self.timeout = db or "", key or "", login or "", timeout
        self.mode = None      # "json2" oder "rpc"
        self.uid = None
        self._xmlid = {}

    # ---------- Transport ----------
    def _post(self, path, payload, headers):
        req = urllib.request.Request(self.url + path, data=json.dumps(payload).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json; charset=utf-8",
                                              "User-Agent": "Lieferroute-Fischgaertnerei/1.0", **headers})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status, json.loads(r.read().decode("utf-8") or "null")
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8") or "null")
            except Exception:
                body = None
            return e.code, body
        except Exception as e:
            raise OdooError("Odoo nicht erreichbar: " + str(e), 0)

    def _json2(self, model, method, ids, context, params):
        body = dict(params)
        if ids is not None:
            body["ids"] = ids
        if context:
            body["context"] = context
        headers = {"Authorization": "bearer " + self.key}
        if self.db:
            headers["X-Odoo-Database"] = self.db
        status, res = self._post(f"/json/2/{model}/{method}", body, headers)
        if status == 200:
            return res
        msg = (res or {}).get("message") if isinstance(res, dict) else None
        raise OdooError(msg or f"HTTP {status}", status)

    def _rpc(self, service, method, *args):
        status, res = self._post("/jsonrpc", {"jsonrpc": "2.0", "method": "call", "id": int(time.time() * 1000),
                                              "params": {"service": service, "method": method, "args": list(args)}}, {})
        if status != 200 or not isinstance(res, dict):
            raise OdooError(f"HTTP {status}", status)
        if res.get("error"):
            d = res["error"].get("data") or {}
            raise OdooError(d.get("message") or res["error"].get("message") or "Odoo-Fehler", 500)
        return res.get("result")

    def _rpc_call(self, model, method, ids, context, params):
        if self.uid is None:
            if not self.login:
                raise OdooError("Für diese Odoo-Version wird zusätzlich der Benutzername (odoo_login) benötigt.", 400)
            self.uid = self._rpc("common", "login", self.db, self.login, self.key)
            if not self.uid:
                raise OdooError("Anmeldung bei Odoo fehlgeschlagen – Benutzer oder API-Schlüssel prüfen.", 401)
        kw = dict(params)
        if context:
            kw["context"] = context
        args = [ids] if ids is not None else []
        return self._rpc("object", "execute_kw", self.db, self.uid, self.key, model, method, args, kw)

    def call(self, model, method, ids=None, context=None, **params):
        if not self.url or not self.key:
            raise OdooError("Odoo ist nicht eingerichtet (Adresse und API-Schlüssel in der Add-on-Konfiguration).", 400)
        if self.mode in (None, "json2"):
            try:
                r = self._json2(model, method, ids, context, params)
                self.mode = "json2"
                return r
            except OdooError as e:
                if self.mode == "json2" or e.status not in (404, 405):
                    raise
                self.mode = "rpc"      # ältere Odoo-Version ohne JSON-2
        return self._rpc_call(model, method, ids, context, params)

    # ---------- Hilfen ----------
    def xmlid(self, module, name):
        k = module + "." + name
        if k not in self._xmlid:
            r = self.call("ir.model.data", "search_read", domain=[["module", "=", module], ["name", "=", name]],
                          fields=["res_id"], limit=1)
            self._xmlid[k] = r[0]["res_id"] if r else None
        return self._xmlid[k]

    def journal(self, name):
        if not name:
            return None
        r = self.call("account.journal", "search_read", domain=[["name", "ilike", name], ["type", "in", ["bank", "cash"]]],
                      fields=["id", "name"], limit=1)
        return r[0] if r else None

    def note(self, model, rid, text):
        self.call(model, "message_post", ids=[rid], body=text, message_type="comment", subtype_xmlid="mail.mt_note")

    # ---------- Fachliche Abläufe ----------
    def status(self, journal_bar, journal_karte):
        comp = self.call("res.company", "search_read", domain=[], fields=["name"], limit=1)
        return {"ok": True, "mode": self.mode, "firma": comp[0]["name"] if comp else "",
                "journal_bar": (self.journal(journal_bar) or {}).get("name"),
                "journal_karte": (self.journal(journal_karte) or {}).get("name")}

    def hat_liefermethoden(self):
        """Gibt es Liefermethoden an Lieferungen? (Odoo-Modul „Versand“/stock_delivery installiert)"""
        if getattr(self, "_hc", None) is None:
            try:
                self._hc = "carrier_id" in (self.call("stock.picking", "fields_get", allfields=["carrier_id"], attributes=["type"]) or {})
            except OdooError:
                self._hc = False
        return self._hc

    TAGE = ["montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag"]

    def oeffnungsfelder(self):
        """Felder „Öffnungszeit Montag … Sonntag“ am Kontakt (in Odoo Studio angelegt). Leere Liste = nicht vorhanden."""
        if not getattr(self, "_of", None):   # solange nichts gefunden: jedes Mal neu nachsehen
            namen = ["x_studio_offnungszeit_" + t for t in self.TAGE]
            try:
                da = self.call("res.partner", "fields_get", allfields=namen, attributes=["type"]) or {}
                self._of = namen if all(n in da for n in namen) else []
            except OdooError:
                self._of = []
        return self._of

    def liefermethoden(self):
        if not self.hat_liefermethoden():
            return []
        r = self.call("delivery.carrier", "search_read", domain=[], fields=["name", "delivery_type"], order="sequence, name")
        return [{"id": c["id"], "name": c["name"], "typ": c.get("delivery_type") or ""} for c in r]

    def telfelder(self):
        """Telefonfelder am Kontakt (phone, und mobile falls vorhanden)."""
        if getattr(self, "_tf", None) is None:
            try:
                fl = self.call("res.partner", "fields_get", allfields=["phone", "mobile"], attributes=["type"]) or {}
            except OdooError:
                fl = {}
            self._tf = [f for f in ("phone", "mobile") if f in fl] or ["phone"]
        return self._tf

    def _tel(self, p):
        for f in self.telfelder():
            v = (p or {}).get(f)
            if v:
                return v
        return ""

    def _tel_rueckgriff(self, partners, weitere_ids):
        """Nummern von Firmenkontakt bzw. Auftraggeber, wenn die Lieferadresse keine hat."""
        ids_ = sorted({i for i in weitere_ids if i} - set(partners))
        extra = {p["id"]: p for p in (self.call("res.partner", "read", ids=ids_, fields=self.telfelder()) if ids_ else [])}
        extra.update(partners)
        return extra

    def bestellfelder(self):
        """Zusatzfelder an der Auftragszeile (Weg B): Stückzahl und Packungsart – über die Bezeichnung gefunden."""
        if getattr(self, "_bf", None) is None:
            bf = {"stueck": None, "packung": None, "einzeln": None}
            try:
                fl = self.call("sale.order.line", "fields_get", attributes=["string", "type", "selection"]) or {}
            except OdooError:
                fl = {}
            for n in sorted(fl):
                f = fl[n] or {}
                if not n.startswith("x_"):
                    continue
                t = (f.get("string") or "") + " " + n
                if not bf["stueck"] and f.get("type") in ("integer", "float") and re.search(r"st(ü|ue|u)ck", t, re.I):
                    bf["stueck"] = n
                if not bf["packung"] and f.get("type") == "selection" and re.search(r"packung", t, re.I):
                    bf["packung"] = n
                    for k, lab in f.get("selection") or []:
                        if re.search(r"einzel", str(lab) + " " + str(k), re.I):
                            bf["einzeln"] = k
            self._bf = bf
        return self._bf

    def kundengruppe(self, partner_id):
        """Kundengruppe (1_handel, 2_gastro, …): aus einem Auswahlfeld am Kontakt, sonst aus dem letzten Auftrag."""
        if getattr(self, "_kgf", None) is None:
            try:
                fl = self.call("res.partner", "fields_get", attributes=["type", "selection"]) or {}
            except OdooError:
                fl = {}
            self._kgf = next((n for n in sorted(fl) if n.startswith("x_") and (fl[n] or {}).get("type") == "selection"
                              and any(str(k) == "2_gastro" for k, _ in (fl[n].get("selection") or []))), "")
        if self._kgf:
            r = self.call("res.partner", "read", ids=[partner_id], fields=[self._kgf, "commercial_partner_id"])
            if r:
                g = r[0].get(self._kgf)
                com = (r[0].get("commercial_partner_id") or [None])[0]
                if not g and com and com != partner_id:
                    c = self.call("res.partner", "read", ids=[com], fields=[self._kgf])
                    g = c[0].get(self._kgf) if c else ""
                if g:
                    return g
        if "x_kundengruppe" in self.auftragsfelder():
            r = self.call("sale.order", "search_read", domain=[["partner_id", "=", partner_id]], fields=["x_kundengruppe"], order="id desc", limit=1)
            if r and r[0].get("x_kundengruppe"):
                return r[0]["x_kundengruppe"]
        return ""

    def bestellinfo(self, partner_id):
        return {"gruppe": self.kundengruppe(partner_id), "stueck": bool(self.bestellfelder()["stueck"])}

    def auftragsfelder(self):
        """Zusatzfelder am Verkaufsauftrag (Wochenablauf): Liefertermin, Lieferadresse, Öffnungszeit am Liefertag …"""
        if not getattr(self, "_af", None):
            namen = ["x_liefertag", "x_liefer_adresse", "x_liefer_tel", "x_oeffnung", "x_studio_vorlage", "x_kundengruppe"]
            try:
                self._af = set(self.call("sale.order", "fields_get", allfields=namen, attributes=["type"]) or {})
            except OdooError:
                self._af = set()
        return self._af

    def lieferungen(self, bis, methoden=None, ohne_methode=True, tag=None):
        """Lieferungen für die Tour.
        Mit Feld „Liefertermin“ am Auftrag (x_liefertag): alle bestätigten Aufträge dieses Tages, egal ob der
        Lieferschein schon abgeschlossen ist (gewogen und verrechnet wird im Büro vor der Fahrt).
        Sonst wie früher: offene Auslieferungen bis 'bis' (UTC)."""
        if tag and "x_liefertag" in self.auftragsfelder():
            return self._lieferungen_auftraege(tag, methoden, ohne_methode)
        return self._lieferungen_offen(bis, methoden, ohne_methode)

    def _lieferungen_auftraege(self, tag, methoden, ohne_methode):
        af = self.auftragsfelder()
        dom = [["x_liefertag", "=", tag], ["state", "=", "sale"]]
        if "x_studio_vorlage" in af:
            dom.append(["x_studio_vorlage", "!=", True])
        hc = self.hat_liefermethoden()
        # Route NICHT mehr per Odoo-Filter am Auftrag: Seit 12/2026 schreibt Odoo die Liefermethode nicht mehr
        # automatisch in den Auftrag (Code-Abbau). Die Route wird unten bestimmt: Auftrag (bewusste Ausnahme)
        # → Lieferadresse → Firmenkontakt.
        sos = self.call("sale.order", "search_read", domain=dom, order="id",
                        fields=["name", "partner_id", "partner_shipping_id", "amount_total", "currency_id", "picking_ids", "invoice_ids"]
                        + (["carrier_id"] if hc else []) + sorted(af - {"x_liefertag", "x_studio_vorlage"}))
        sos = [so for so in sos if so.get("x_kundengruppe") != "5_eigen"]          # Eigenbedarf wird nicht ausgeliefert
        pids = sorted({so["partner_shipping_id"][0] for so in sos if so.get("partner_shipping_id")})
        pfelder = ["name", "street", "zip", "city", "email", "commercial_partner_id"] + self.telfelder() + (["property_delivery_carrier_id"] if hc else [])
        partners = {p["id"]: p for p in (self.call("res.partner", "read", ids=pids, fields=pfelder) if pids else [])}
        if hc:
            routen = {i: p.get("property_delivery_carrier_id") for i, p in partners.items()}
            fids = sorted({(p.get("commercial_partner_id") or [None])[0] for p in partners.values()} - set(partners) - {None})
            for f in (self.call("res.partner", "read", ids=fids, fields=["property_delivery_carrier_id"]) if fids else []):
                routen[f["id"]] = f.get("property_delivery_carrier_id")
            for so in sos:
                pa = partners.get((so.get("partner_shipping_id") or [0])[0], {})
                so["carrier_id"] = (so.get("carrier_id") or routen.get(pa.get("id"))
                                    or routen.get((pa.get("commercial_partner_id") or [None])[0]) or False)
            if methoden is not None:
                sos = [so for so in sos if (so["carrier_id"][0] in methoden if so["carrier_id"] else ohne_methode)]
        telp = self._tel_rueckgriff(partners, [(p.get("commercial_partner_id") or [None])[0] for p in partners.values()]
                                    + [(so.get("partner_id") or [None])[0] for so in sos])
        kids = sorted({i for so in sos for i in (so.get("picking_ids") or [])})
        picks = {p["id"]: p for p in (self.call("stock.picking", "read", ids=kids, fields=["name", "state", "picking_type_code"]) if kids else [])}
        iids = sorted({i for so in sos for i in (so.get("invoice_ids") or [])})
        invs = {i["id"]: i for i in (self.call("account.move", "read", ids=iids,
                fields=["name", "state", "move_type", "payment_state", "amount_residual", "amount_total"]) if iids else [])}
        out = []
        for so in sos:
            pa = partners.get((so.get("partner_shipping_id") or [0])[0], {})
            com = pa.get("commercial_partner_id") or so.get("partner_id") or [pa.get("id"), pa.get("name")]
            ps = [picks[i] for i in (so.get("picking_ids") or []) if i in picks and picks[i].get("picking_type_code") == "outgoing" and picks[i].get("state") != "cancel"]
            pk = ps[-1] if ps else None
            rg = [invs[i] for i in (so.get("invoice_ids") or []) if i in invs and invs[i].get("move_type") == "out_invoice" and invs[i].get("state") == "posted"]
            adr = (so.get("x_liefer_adresse") or "").strip() or ", ".join(x for x in [pa.get("street") or "", " ".join(x for x in [pa.get("zip") or "", pa.get("city") or ""] if x)] if x)
            out.append({
                "picking_id": pk["id"] if pk else None, "picking": pk["name"] if pk else "", "datum": tag,
                "ls_fertig": bool(pk and pk.get("state") == "done"),
                "sale_id": so["id"], "auftrag": so["name"],
                "betrag": round(sum(i.get("amount_residual") or 0 for i in rg), 2) if rg else so.get("amount_total"),
                "rechnung": ", ".join(i["name"] for i in rg),
                "bezahlt": bool(rg) and all(i.get("payment_state") in ("paid", "in_payment", "reversed") for i in rg),
                "waehrung": (so.get("currency_id") or [0, "EUR"])[1],
                "partner_id": pa.get("id"), "firma_id": com[0] if com else pa.get("id"),
                "name": (com[1] if com and com[1] else pa.get("name")) or "",
                "kontakt": pa.get("name") or "",
                "adresse": adr, "telefon": (so.get("x_liefer_tel") or self._tel(pa) or self._tel(telp.get((pa.get("commercial_partner_id") or [None])[0]))
                            or self._tel(telp.get((so.get("partner_id") or [None])[0])) or ""), "email": pa.get("email") or "",
                "methode_id": (so.get("carrier_id") or [None])[0], "methode": (so.get("carrier_id") or [None, ""])[1] if so.get("carrier_id") else "",
                **({"oeffnung_tag": (so.get("x_oeffnung") or "").strip(), "tag": tag} if "x_oeffnung" in af else {}),
            })
        return out

    def _lieferungen_offen(self, bis, methoden=None, ohne_methode=True):
        dom = [["picking_type_code", "=", "outgoing"], ["state", "in", ["confirmed", "waiting", "assigned"]], ["scheduled_date", "<=", bis]]
        hc = self.hat_liefermethoden()
        if hc and methoden is not None:
            dom.append(["carrier_id", "in", list(methoden) + ([False] if ohne_methode else [])])
        picks = self.call("stock.picking", "search_read", domain=dom,
                          fields=["name", "partner_id", "origin", "scheduled_date", "state", "sale_id"] + (["carrier_id"] if hc else []),
                          order="scheduled_date")
        pids = sorted({p["partner_id"][0] for p in picks if p.get("partner_id")})
        sids = sorted({p["sale_id"][0] for p in picks if p.get("sale_id")})
        of = self.oeffnungsfelder()
        partners = {p["id"]: p for p in (self.call("res.partner", "read", ids=pids,
                    fields=["name", "street", "zip", "city", "email", "commercial_partner_id"] + self.telfelder() + of) if pids else [])}
        telp = self._tel_rueckgriff(partners, [(p.get("commercial_partner_id") or [None])[0] for p in partners.values()])
        # Öffnungszeiten stehen meist bei der Firma, die Lieferadresse kann eigene haben
        firmen = {}
        if of:
            fids = sorted({p["commercial_partner_id"][0] for p in partners.values() if p.get("commercial_partner_id")} - set(partners))
            firmen = {p["id"]: p for p in (self.call("res.partner", "read", ids=fids, fields=of) if fids else [])}
            firmen.update(partners)
        sales = {s["id"]: s for s in (self.call("sale.order", "read", ids=sids,
                 fields=["name", "amount_total", "currency_id", "partner_id"]) if sids else [])}
        out = []
        for p in picks:
            pa = partners.get((p.get("partner_id") or [0])[0], {})
            so = sales.get((p.get("sale_id") or [0])[0], {})
            com = pa.get("commercial_partner_id") or [pa.get("id"), pa.get("name")]
            oz = None
            if of:
                oz = [(pa.get(f) or "").strip() for f in of]
                if not any(oz):
                    fa = firmen.get(com[0] if com else None, {})
                    oz = [(fa.get(f) or "").strip() for f in of]
            out.append({
                "picking_id": p["id"], "picking": p["name"], "datum": p.get("scheduled_date"),
                "sale_id": so.get("id"), "auftrag": so.get("name") or p.get("origin") or "",
                "betrag": so.get("amount_total"), "waehrung": (so.get("currency_id") or [0, "EUR"])[1],
                "partner_id": pa.get("id"), "firma_id": com[0] if com else pa.get("id"),
                "name": (com[1] if com and com[1] else pa.get("name")) or "",
                "kontakt": pa.get("name") or "",
                "adresse": ", ".join(x for x in [pa.get("street") or "", " ".join(x for x in [pa.get("zip") or "", pa.get("city") or ""] if x)] if x),
                "telefon": self._tel(pa) or self._tel(telp.get(com[0] if com else None)) or "", "email": pa.get("email") or "",
                "methode_id": (p.get("carrier_id") or [None])[0], "methode": (p.get("carrier_id") or [None, ""])[1] if p.get("carrier_id") else "",
                **({"oeffnung": oz} if oz is not None else {}),
            })
        return out

    def liefern(self, picking_id, leergut_text, bestand_text, mail, kuehlbox="", sale_id=None, fahrzeug="", nachtrag=False):
        """Zustellung vermerken, Leergut abgleichen, auf Wunsch Lieferschein senden. Mehrfaches Aufrufen schadet nicht.
        Mengen und Gewichte werden NIE verändert und der Lieferschein wird NICHT abgeschlossen – das macht das Büro nach dem Wiegen."""
        res = {"lieferung": "", "lieferschein": ""}
        p = None
        if picking_id:
            r = self.call("stock.picking", "read", ids=[picking_id], fields=["state", "partner_id", "name", "sale_id"])
            if not r:
                raise OdooError("Lieferung nicht mehr in Odoo vorhanden.", 404)
            p = r[0]
            sale_id = sale_id or (p.get("sale_id") or [None])[0]
        so = None
        if sale_id:
            r = self.call("sale.order", "read", ids=[sale_id], fields=["name", "partner_shipping_id"])
            so = r[0] if r else None
        if not p and not so:
            raise OdooError("Auftrag nicht mehr in Odoo vorhanden.", 404)
        partner = ((p or {}).get("partner_id") or (so or {}).get("partner_shipping_id") or [None])[0]
        beleg = p["name"] if p else so["name"]
        ziel = ("stock.picking", picking_id) if p else ("sale.order", sale_id)
        offen = bool(p) and p["state"] != "done"
        if nachtrag:                                   # nachträgliche Änderung: Zustellung ist schon vermerkt
            res["lieferung"] = "Nachtrag"
        else:
            self.note(ziel[0], ziel[1], "Zugestellt am " + time.strftime("%d.%m.%Y um %H:%M") + " (Lieferroute" + (", " + fahrzeug if fahrzeug else "") + ").")
            res["lieferung"] = "Zustellung vermerkt" + (" · Lieferschein in Odoo noch offen" if offen else "")
        if leergut_text:
            txt = ("Leergut-Korrektur (" if nachtrag else "Leergut (") + beleg + ", Lieferroute): " + leergut_text + (" · Offen beim Kunden: " + bestand_text if bestand_text else "")
            for model, rid in (ziel, ("res.partner", partner)):
                if rid:
                    try:
                        self.note(model, rid, txt)
                    except OdooError:
                        pass
        if mail:
            em = self.call("res.partner", "read", ids=[partner], fields=["email"])[0].get("email") if partner else ""
            tid = self.xmlid("stock", "mail_template_data_delivery_confirmation")
            if not p or offen:
                res["lieferschein"] = "nicht gesendet – in Odoo noch nicht abgeschlossen"
            elif not em:
                res["lieferschein"] = "keine E-Mail-Adresse"
            elif not tid:
                res["lieferschein"] = "Vorlage fehlt"
            else:
                self.call("mail.template", "send_mail", ids=[tid], res_id=picking_id, force_send=True)
                res["lieferschein"] = "gesendet an " + em
        else:
            res["lieferschein"] = "nicht gewünscht"
        return res

    def rechnung(self, sale_id, zahlung, journal_bar, journal_karte, hinweis="", senden=False):
        """Zahlung auf die bestehende Rechnung buchen. Die App erstellt und bucht keine Rechnungen mehr (verrechnet wird
        im Büro nach gewogenem Gewicht) und sendet sie nur, wenn es ausdrücklich verlangt wird."""
        so = self.call("sale.order", "read", ids=[sale_id], fields=["name", "invoice_ids", "partner_invoice_id"])
        if not so:
            raise OdooError("Verkaufsauftrag nicht gefunden.", 404)
        so = so[0]
        inv = self._rechnung_finden(so.get("invoice_ids") or [])
        if not inv:
            raise OdooError("Für " + so["name"] + " gibt es in Odoo noch keine Rechnung – nichts gebucht. Bitte im Büro verrechnen.", 409)
        if inv["state"] == "draft":
            raise OdooError("Die Rechnung zu " + so["name"] + " ist in Odoo noch ein Entwurf – nichts gebucht. Bitte im Büro buchen.", 409)
        inv = self.call("account.move", "read", ids=[inv["id"]], fields=["name", "state", "payment_state", "amount_residual", "partner_id", "is_move_sent"])[0]
        res = {"rechnung": inv["name"], "zahlung": "", "versand": ""}
        if zahlung in ("bar", "karte") and inv["payment_state"] not in ("paid", "in_payment"):
            j = self.journal(journal_bar if zahlung == "bar" else journal_karte)
            if not j:
                raise OdooError("Zahlungskonto „" + (journal_bar if zahlung == "bar" else journal_karte) + "“ in Odoo nicht gefunden.", 400)
            ctx = {"active_model": "account.move", "active_ids": [inv["id"]], "active_id": inv["id"]}
            wid = self.call("account.payment.register", "create", vals_list=[{"journal_id": j["id"], "payment_date": time.strftime("%Y-%m-%d")}], context=ctx)
            wid = wid[0] if isinstance(wid, list) else wid
            self.call("account.payment.register", "action_create_payments", ids=[wid], context=ctx)
            res["zahlung"] = "gebucht (" + j["name"] + ")"
        elif zahlung in ("bar", "karte"):
            res["zahlung"] = "war schon bezahlt"
        else:
            res["zahlung"] = "Überweisung (offen)"
        if hinweis:
            try:
                self.note("account.move", inv["id"], hinweis)
            except OdooError:
                pass
        if not senden:
            res["versand"] = "nicht gesendet (macht das Büro)"
            return res
        partner = (inv.get("partner_id") or [None])[0]
        em = self.call("res.partner", "read", ids=[partner], fields=["email"])[0].get("email") if partner else ""
        tid = self.xmlid("account", "email_template_edi_invoice")
        if not em:
            res["versand"] = "keine E-Mail-Adresse"
        elif not tid:
            res["versand"] = "Vorlage fehlt"
        else:
            self.call("mail.template", "send_mail", ids=[tid], res_id=inv["id"], force_send=True)
            try:
                self.call("account.move", "write", ids=[inv["id"]], vals={"is_move_sent": True})
            except OdooError:
                pass
            res["versand"] = "gesendet an " + em
        return res

    def _rechnung_finden(self, ids):
        if not ids:
            return None
        invs = self.call("account.move", "read", ids=ids, fields=["state", "move_type"])
        invs = [i for i in invs if i.get("move_type") == "out_invoice" and i.get("state") != "cancel"]
        return invs[-1] if invs else None

    # ---------- Auftragspositionen, Mengen, neue Bestellung, Notizen ----------
    def positionen(self, sale_id):
        so = self.call("sale.order", "read", ids=[sale_id], fields=["name", "order_line", "amount_total", "partner_id", "state", "invoice_ids"])
        if not so:
            raise OdooError("Verkaufsauftrag nicht gefunden.", 404)
        so = so[0]
        lines = self.call("sale.order.line", "read", ids=so.get("order_line") or [],
                          fields=["product_id", "name", "product_uom_qty", "price_unit", "price_subtotal", "display_type", "qty_delivered"]
                          + ([self.bestellfelder()["stueck"]] if self.bestellfelder()["stueck"] else [])) if so.get("order_line") else []
        lines = [l for l in lines if not l.get("display_type") and l.get("product_id")]
        prods = {p["id"]: p for p in (self.call("product.product", "read", ids=sorted({l["product_id"][0] for l in lines}), fields=["uom_id"]) if lines else [])}
        inv = self._rechnung_finden(so.get("invoice_ids") or [])
        return {"auftrag": so["name"], "betrag": so.get("amount_total"), "partner_id": (so.get("partner_id") or [None])[0],
                "status": so.get("state"), "rechnung": bool(inv and inv.get("state") == "posted"),
                "positionen": [{"id": l["id"], "product_id": l["product_id"][0], "produkt": l["product_id"][1], "text": l.get("name") or "",
                                "menge": l.get("product_uom_qty") or 0, "preis": l.get("price_unit"), "summe": l.get("price_subtotal"),
                                "einheit": ((prods.get(l["product_id"][0]) or {}).get("uom_id") or [0, ""])[1],
                                "stueck": (l.get(self.bestellfelder()["stueck"]) or 0) if self.bestellfelder()["stueck"] else None} for l in lines]}

    def produkte(self, q):
        dom = [["sale_ok", "=", True]]
        if q:
            dom.append(["name", "ilike", q])
        r = self.call("product.product", "search_read", domain=dom, fields=["display_name", "lst_price", "uom_id"], limit=15)
        return [{"product_id": p["id"], "produkt": p.get("display_name") or "", "preis": p.get("lst_price"),
                 "einheit": (p.get("uom_id") or [0, ""])[1]} for p in r]

    def menge_aendern(self, sale_id, mengen, grund=""):
        """mengen = {Positions-ID: neue Menge}. Nur solange noch keine gebuchte Rechnung existiert."""
        raise OdooError("Menge ändern ist in der App abgeschaltet: verrechnet wird das gewogene Gewicht. Bitte im Büro ändern.", 409)
        info = self.positionen(sale_id)
        if info["rechnung"]:
            raise OdooError("Für " + info["auftrag"] + " gibt es schon eine gebuchte Rechnung – Menge bitte in Odoo per Gutschrift korrigieren.", 409)
        alt = {p["id"]: p for p in info["positionen"]}
        geaendert = []
        for lid, q in mengen.items():
            lid, q = int(lid), max(0.0, float(q))
            if lid not in alt or abs(alt[lid]["menge"] - q) < 1e-9:
                continue
            try:
                self.call("sale.order.line", "write", ids=[lid], vals={"product_uom_qty": q})
            except OdooError as e:
                raise OdooError("Menge konnte nicht geändert werden (" + e.msg + "). Ist der Auftrag in Odoo gesperrt?", e.status)
            geaendert.append(alt[lid]["produkt"] + ": " + _zahl(alt[lid]["menge"]) + " → " + _zahl(q))
        so = self.call("sale.order", "read", ids=[sale_id], fields=["amount_total"])[0]
        if geaendert:
            try:
                self.note("sale.order", sale_id, "Menge bei der Lieferung geändert (Lieferroute): " + "; ".join(geaendert) +
                          (" – " + grund if grund else ""))
            except OdooError:
                pass
        return {"geaendert": geaendert, "betrag": so.get("amount_total")}

    def benutzer(self, name):
        if not name:
            return None
        for dom in ([["login", "=", name]], [["name", "ilike", name]]):
            r = self.call("res.users", "search_read", domain=dom, fields=["id", "name"], limit=1)
            if r:
                return r[0]
        return None

    def aufgabe(self, model, rid, titel, text, user_name="", tage=0):
        vals = {"act_type_xmlid": "mail.mail_activity_data_todo", "summary": titel, "note": html.escape(text),
                "date_deadline": time.strftime("%Y-%m-%d", time.localtime(time.time() + tage * 86400))}
        u = self.benutzer(user_name)
        if u:
            vals["user_id"] = u["id"]
        try:
            self.call(model, "activity_schedule", ids=[rid], **vals)
            return "Aufgabe für " + (u["name"] if u else "Odoo") + " angelegt"
        except OdooError:
            self.note(model, rid, titel + ": " + text)
            return "als Notiz vermerkt"

    def neue_bestellung(self, partner_id, positionen, datum, notiz, user_name="", vorlage=""):
        """Legt ein Angebot (nicht bestätigt) an. positionen = [{product_id, menge, einheit: "stk"|"kg"}].
        Stück: Stückzahl ins Stück-Feld der Zeile (Weg B), Packungsart „einzeln“ außer bei Gastro;
        die kg-Menge wird nur geschätzt, wenn das Produkt ein Durchschnittsgewicht hat – gewogen wird im Büro."""
        pos = [p for p in positionen if float(p.get("menge") or 0) > 0]
        if not pos:
            raise OdooError("Keine Positionen mit Menge.", 400)
        bf = self.bestellfelder()
        stk = [p for p in pos if p.get("einheit") == "stk"]
        if stk and not bf["stueck"]:
            raise OdooError("In Odoo gibt es an der Auftragszeile kein Feld für die Stückzahl – bitte in kg bestellen.", 400)
        gruppe = self.kundengruppe(int(partner_id)) if stk else ""
        prods = {}
        if stk:
            pf = self.call("product.product", "fields_get", attributes=["string", "type"]) or {}
            gw = next((n for n in sorted(pf) if n.startswith("x_") and (pf[n] or {}).get("type") == "float"
                       and re.search(r"durchschnitt", (pf[n].get("string") or "") + " " + n, re.I)), None)
            prods = {p["id"]: p for p in self.call("product.product", "read", ids=sorted({int(p["product_id"]) for p in stk}),
                                                    fields=["uom_id", "display_name"] + ([gw] if gw else []))}
        lines, texte, unsicher = [], [], []
        for p in pos:
            menge = float(p["menge"])
            v = {"product_id": int(p["product_id"])}
            if p.get("einheit") == "stk":
                n = int(round(menge))
                pr = prods.get(int(p["product_id"]), {})
                uom = ((pr.get("uom_id") or [0, ""])[1] or "").lower()
                v[bf["stueck"]] = n
                if not re.search(r"kg|gramm|\bg\b", uom):            # Glas, Stück …: Menge = Stückzahl
                    v["product_uom_qty"] = n
                else:
                    g = next((pr[k] for k in pr if k.startswith("x_") and isinstance(pr[k], (int, float)) and pr[k]), 0)
                    if g:
                        v["product_uom_qty"] = round(n * (g / 1000.0 if g > 5 else g), 3)
                    else:
                        v["product_uom_qty"] = 0
                        unsicher.append(pr.get("display_name") or str(p["product_id"]))
                if bf["packung"] and bf["einzeln"] and gruppe != "2_gastro":
                    v[bf["packung"]] = bf["einzeln"]
                texte.append(_zahl(n) + " Stück " + (pr.get("display_name") or ""))
            else:
                v["product_uom_qty"] = menge
            lines.append([0, 0, v])
        vals = {"partner_id": int(partner_id), "order_line": lines}
        if datum:
            vals["commitment_date"] = datum + " 06:00:00" if len(datum) == 10 else datum
            if "x_liefertag" in self.auftragsfelder():
                vals["x_liefertag"] = datum[:10]
        if vorlage:
            vals["origin"] = vorlage
        r = self.call("sale.order", "create", vals_list=[vals])
        sid = r[0] if isinstance(r, list) else r
        so = self.call("sale.order", "read", ids=[sid], fields=["name", "amount_total"])[0]
        text = "Neue Bestellung bei der Lieferung aufgenommen" + (" für " + _datum(datum) if datum else "") + (". Wunsch: " + notiz if notiz else "") + "."
        if texte:
            text += " Bestellt in Stück: " + ", ".join(texte) + "."
        if unsicher:
            text += " kg-Menge noch offen (kein Durchschnittsgewicht hinterlegt): " + ", ".join(unsicher) + "."
        try:
            self.note("sale.order", sid, text)
        except OdooError:
            pass
        auf = self.aufgabe("sale.order", sid, "Angebot aus Lieferroute prüfen und bestätigen", text, user_name)
        return {"angebot": so["name"], "angebot_id": sid, "betrag": so.get("amount_total"), "aufgabe": auf, "kg_offen": unsicher}

    def notiz(self, partner_id, text, art, user_name=""):
        titel = {"naechste": "Für die nächste Lieferung", "dauerhaft": "Dauerhafter Hinweis", "buero": "Wunsch/Anmerkung vom Kunden"}.get(art, "Notiz")
        self.note("res.partner", int(partner_id), titel + " (Lieferroute): " + text)
        res = {"notiz": "beim Kunden vermerkt"}
        if art == "buero":
            res["aufgabe"] = self.aufgabe("res.partner", int(partner_id), titel, text, user_name)
        return res


def _zahl(x):
    return ("%g" % x).replace(".", ",")


def _datum(d):
    try:
        y, m, t = d[:10].split("-")
        return f"{int(t)}.{int(m)}.{y}"
    except Exception:
        return d
