#!/usr/bin/env python3
"""Lieferroute – Home-Assistant-Add-on-Server.

Liefert die Web-App aus, speichert Kunden und Tour in /data und fragt
TomTom (Geocoding, Routing) mit dem Schlüssel aus den Add-on-Optionen ab.
Nur Python-Standardbibliothek.
"""
import json, os, re, sys, threading, time, urllib.parse, urllib.request, urllib.error, hmac, hashlib, secrets, html
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from odoo import Odoo, OdooError
from helfer import Helfer
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB_FILE = os.path.join(DATA_DIR, "lieferroute.json")
OPT_FILE = os.path.join(DATA_DIR, "options.json")
WWW_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "www")
PORT = int(os.environ.get("PORT", "8099"))
PUBLIC_PORT = int(os.environ.get("PUBLIC_PORT", "8100"))   # Web-App mit eigenem Login
SESSION_DAYS = 90
TOMTOM_BASE = os.environ.get("TOMTOM_BASE", "https://api.tomtom.com")  # nur für Tests änderbar
# Ingress-Proxy des Supervisors; lokale Tests zusätzlich erlaubt
ALLOWED = {"172.30.32.2", "127.0.0.1", "::1"}
if os.environ.get("ALLOW_ALL") == "1":
    ALLOWED = None

lock = threading.Lock()
state = {"version": 0, "kunden": {}, "tour": [], "tour_odoo": {}, "geo": {}, "fahrten": {}, "odoo_ops": {}, "sumup": {}}
live = {}            # Fahrzeug -> letzter Live-Stand (nur im Speicher, schont die SD/eMMC)
tiles = {}           # Kartenkacheln-Cache
tiles_order = []
temps = {}           # Fahrzeug -> {"c", "seit", "abgefragt", "online", "fehler"}
GOVEE_BASE = os.environ.get("GOVEE_BASE", "https://openapi.api.govee.com")


def load_state():
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, encoding="utf-8") as f:
                state.update(json.load(f))
        except Exception as e:  # beschädigte Datei nicht überschreiben
            print("Konnte Datenbank nicht lesen:", e)
            os.replace(DB_FILE, DB_FILE + ".defekt-" + str(int(time.time())))


def is_zentrale(user):
    """Zentrale = Benutzer mit Haken „zentrale“ in der Konfiguration: sieht alle Touren und darf sie ändern."""
    u = (user or "").strip().lower()
    return any((x.get("name") or "").strip().lower() == u and x.get("zentrale") for x in options().get("benutzer") or []) if u else False


def ukey(user):
    return (user or "standard").strip().lower()


def befehl_neu(an, von, zentrale, art, ids, odoo=None, folge=None, auto=False):
    """Änderungswunsch an die Tour eines Benutzers. Er gilt erst, wenn dessen App ihn bestätigt (außer auto)."""
    ids = [i for i in ids if i in state["kunden"]]
    if not ids:
        return None
    b = {"id": secrets.token_hex(6), "an": an, "von": von, "zentrale": bool(zentrale), "art": art, "ids": ids,
         "namen": [state["kunden"][i].get("name") or state["kunden"][i].get("adresse") or i for i in ids],
         "odoo": odoo or {}, "folge": folge, "auto": bool(auto), "zeit": int(time.time())}
    state.setdefault("befehle", {}).setdefault(ukey(an), []).append(b)
    return b


def befehl_log(b, status, grund=""):
    log = state.setdefault("befehl_log", [])
    log.append({"zeit": int(time.time()), "an": b["an"], "von": b["von"], "art": b["art"], "namen": b["namen"],
                "folge": (b.get("folge") or {}).get("an") or "", "status": status, "grund": str(grund)[:120]})
    del log[:-40]


def tour_of(user):
    """Jeder Benutzer hat seine eigene Tour. Wer noch keine hat, startet mit der bisherigen gemeinsamen Tour."""
    key = (user or "standard").strip().lower()
    alle = state.setdefault("touren", {})
    if key not in alle:
        alle[key] = {"ids": list(state.get("tour") or []), "odoo": dict(state.get("tour_odoo") or {}), "tag": ""}
    return alle[key]


def save_state():
    tmp = DB_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, DB_FILE)


def options():
    try:
        with open(OPT_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def users():
    out = {}
    for u in options().get("benutzer") or []:
        n, pw = (u.get("name") or "").strip(), u.get("passwort") or ""
        if n and pw:
            out[n.lower()] = (n, pw)
    return out


# ---------- Sitzungen (signiertes Cookie) ----------
def secret():
    p = os.path.join(DATA_DIR, "session.key")
    if not os.path.exists(p):
        with open(p, "w") as f:
            f.write(secrets.token_hex(32))
    with open(p) as f:
        return f.read().strip().encode()


def make_token(name):
    exp = int(time.time()) + SESSION_DAYS * 86400
    body = urllib.parse.quote(name) + "|" + str(exp)
    sig = hmac.new(secret(), body.encode(), hashlib.sha256).hexdigest()
    return body + "|" + sig


def check_token(tok):
    try:
        qname, exp, sig = tok.split("|")
        body = qname + "|" + exp
        if not hmac.compare_digest(sig, hmac.new(secret(), body.encode(), hashlib.sha256).hexdigest()):
            return None
        if int(exp) < time.time():
            return None
        name = urllib.parse.unquote(qname)
        return name if name.lower() in users() else None   # gelöschte Benutzer sofort aussperren
    except Exception:
        return None


fails = {}   # IP -> [Zeitpunkte fehlgeschlagener Logins]


def too_many(ip):
    now = time.time()
    fails[ip] = [t for t in fails.get(ip, []) if now - t < 900]
    return len(fails[ip]) >= 8


LOGIN_HTML = """<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#1F4A40"><link rel="manifest" href="manifest.webmanifest">
<link rel="apple-touch-icon" href="apple-touch-icon.png"><meta name="apple-mobile-web-app-capable" content="yes">
<title>Lieferroute – Anmelden</title>
<style>:root{--bg:#E9F0EC;--s:#fff;--ink:#16302A;--m:#55706A;--l:#C9D8D1;--p:#1F4A40;--pi:#fff;--w:#A6461F}
@media (prefers-color-scheme:dark){:root{--bg:#0F1D1A;--s:#172925;--ink:#E4EFEA;--m:#93AEA6;--l:#2A433D;--p:#5FB39E;--pi:#0B1A16;--w:#F08A5D}}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:var(--bg);color:var(--ink);font:17px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;padding:16px}
form{background:var(--s);border:1px solid var(--l);border-radius:16px;padding:22px;width:100%;max-width:380px}
img{width:64px;height:64px;border-radius:14px;display:block;margin:0 auto 10px}h1{font-size:1.4rem;text-align:center;margin:0 0 4px}
p{color:var(--m);text-align:center;margin:0 0 18px;font-size:.95rem}label{display:block;font-weight:700;margin:12px 0 6px}
input{width:100%;font:inherit;color:var(--ink);background:var(--bg);border:2px solid var(--l);border-radius:12px;padding:12px}
button{width:100%;margin-top:18px;font:inherit;font-weight:700;border:0;border-radius:12px;padding:14px;background:var(--p);color:var(--pi)}
.err{color:var(--w);font-weight:700}</style></head><body>
<form method="post" action="login"><img src="icon-192.png" alt=""><h1>Lieferroute</h1><p>Fischgärtnerei</p>%MSG%
<label for="n">Benutzer</label><input id="n" name="name" autocomplete="username" autocapitalize="none" required value="%NAME%">
<label for="p">Passwort</label><input id="p" name="passwort" type="password" autocomplete="current-password" required>
<button>Anmelden</button></form></body></html>"""


# ---------- Odoo ----------
_odoo = {"cfg": None, "client": None}
odoo_lock = threading.Lock()


def odoo_cfg():
    o = options()
    return {"url": (o.get("odoo_url") or "").strip(), "db": (o.get("odoo_db") or "").strip(),
            "key": (o.get("odoo_api_key") or "").strip(), "login": (o.get("odoo_login") or "").strip(),
            "bar": (o.get("odoo_journal_bar") or "Bargeld").strip(), "karte": (o.get("odoo_journal_karte") or "SumUp").strip(),
            "sumup_key": (o.get("sumup_affiliate_key") or "").strip(), "sumup_app": (o.get("sumup_app_id") or "").strip(),
            "public_url": (o.get("oeffentliche_adresse") or "").strip().rstrip("/"),
            "buero": (o.get("odoo_buero_benutzer") or "").strip()}


def odoo_client():
    c = odoo_cfg()
    sig = (c["url"], c["db"], c["key"], c["login"])
    if _odoo["cfg"] != sig:
        base = os.environ.get("ODOO_URL_OVERRIDE") or c["url"]
        _odoo["client"], _odoo["cfg"] = Odoo(base, c["db"], c["key"], c["login"]), sig
    return _odoo["client"], c


helfer = Helfer(lambda: odoo_client(), threading.Lock())


def pickerl_lieferscheine(tag):
    """Auslieferungen eines Liefertages für die Pickerl-Seite."""
    c = helfer.c
    sos = c("sale.order", "search_read", domain=[["x_liefertag", "=", tag], ["state", "=", "sale"]], fields=["name", "picking_ids", "partner_shipping_id"])
    pids = [i for so in sos for i in so["picking_ids"]]
    if not pids:
        return []
    pf = helfer.felder("stock.picking")
    ps = c("stock.picking", "read", ids=pids, fields=["name", "partner_id", "state", "picking_type_code", "move_ids", "x_pickerl_log", "origin"]
           + (["x_waagengruppe"] if "x_waagengruppe" in pf else []))
    ps = [p for p in ps if p["picking_type_code"] == "outgoing" and p["state"] != "cancel"]
    mids = [i for p in ps for i in p["move_ids"]]
    ms = {m["id"]: m for m in (c("stock.move", "read", ids=mids, fields=["product_id", "product_uom_qty", "quantity", "x_gescannt_kg", "x_gescannt_stk", "x_in_kiste", "state"]) if mids else [])}
    out = []
    for p in ps:
        out.append({"id": p["id"], "name": p["name"], "kunde": (p.get("partner_id") or [0, ""])[1], "state": p["state"],
                    "auftrag": p.get("origin") or "", "gruppe": p.get("x_waagengruppe") or "",
                    "log": [z for z in (p.get("x_pickerl_log") or "").split("\n") if z.strip()],
                    "zeilen": [{"produkt": (m.get("product_id") or [0, ""])[1], "soll": m["product_uom_qty"], "kg": m.get("x_gescannt_kg") or 0,
                                "stk": m.get("x_gescannt_stk") or 0, "kiste": m.get("x_in_kiste"), "fertig": m["state"] == "done"}
                               for m in (ms.get(i) for i in p["move_ids"]) if m and m["state"] != "cancel"]})
    out.sort(key=lambda x: x["kunde"])
    return out


def tomtom_key():
    return (options().get("tomtom_key") or os.environ.get("TOMTOM_KEY", "")).strip()


class TomTomError(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


def tomtom_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Lieferroute-HA/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            body = json.loads(e.read().decode("utf-8"))
            detail = (body.get("error") or {}).get("description") or (body.get("detailedError") or {}).get("message") or body.get("errorText") or ""
        except Exception:
            pass
        raise TomTomError(e.code, detail or e.reason)
    except Exception as e:
        raise TomTomError(0, str(e))


def geocode(q, key):
    url = (TOMTOM_BASE + "/search/2/geocode/" + urllib.parse.quote(q) + ".json?" +
           urllib.parse.urlencode({"key": key, "countrySet": "AT", "limit": 1, "language": "de-DE"}))
    res = (tomtom_get(url).get("results") or [])
    if not res:
        return None
    r = res[0]
    t = r.get("type", "")
    sicher = "hoch" if t == "Point Address" else ("mittel" if t in ("Street", "Address Range", "Cross Street") else "niedrig")
    return {"lat": r["position"]["lat"], "lon": r["position"]["lon"],
            "ort": (r.get("address") or {}).get("freeformAddress", ""), "sicher": sicher}


def route(locations, depart_at, key):
    locs = ":".join(f"{float(a):.6f},{float(b):.6f}" for a, b in locations)
    params = {"key": key, "travelMode": "car", "routeType": "fastest", "traffic": "true"}
    if depart_at:
        params["departAt"] = depart_at
    url = TOMTOM_BASE + "/routing/1/calculateRoute/" + locs + "/json?" + urllib.parse.urlencode(params)
    data = tomtom_get(url)
    legs = ((data.get("routes") or [{}])[0]).get("legs") or []
    return [{"s": l["summary"]["travelTimeInSeconds"], "m": l["summary"]["lengthInMeters"]} for l in legs]


class Handler(BaseHTTPRequestHandler):
    server_version = "Lieferroute/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # ruhiges Log
        pass

    # ---------- Helfer ----------
    def _allowed(self):
        if ALLOWED is not None and self.client_address[0] not in ALLOWED:
            self._json({"error": "forbidden"}, 403)
            return False
        return True

    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1_000_000:
            raise ValueError("zu groß")
        return json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}

    def _path(self):
        p = urllib.parse.urlparse(self.path)
        return p.path, urllib.parse.parse_qs(p.query)

    STATIC = {"/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
              "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
              "/icon-192.png": ("icon-192.png", "image/png"), "/icon-512.png": ("icon-512.png", "image/png"),
              "/icon-maskable.png": ("icon-maskable.png", "image/png"),
              "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png")}
    public = False
    user = ""

    def _file(self, name, ctype, cache="no-cache"):
        with open(os.path.join(WWW_DIR, name), "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, text, status=200, cookie=None):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, to, cookie=None):
        self.send_response(303)
        self.send_header("Location", to)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _ip(self):
        return self.headers.get("CF-Connecting-IP") or self.client_address[0]

    def _cookie(self, value, max_age):
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "") == "https" else ""
        return f"lr_session={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax{secure}"

    def _session(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "lr_session":
                return check_token(v)
        return None

    def _gate(self, path):
        """True = Anfrage weiter bearbeiten. Kümmert sich um Login, Logout und öffentliche Dateien."""
        if not self.public:
            if not self._allowed():
                return False
            if path == "/sumup":
                self._sumup_callback()
                return False
            self.user = self.headers.get("X-Remote-User-Display-Name", "")
            if path in self.STATIC:
                self._file(*self.STATIC[path])
                return False
            return True
        if path in self.STATIC:
            self._file(*self.STATIC[path], cache="public, max-age=3600" if path.endswith(".png") else "no-cache")
            return False
        if path == "/sumup":
            self._sumup_callback()
            return False
        if path == "/logout":
            self._redirect("login", self._cookie("", 0))
            return False
        if path == "/login":
            if self.command == "POST":
                self._do_login()
            elif not users():
                self._html(LOGIN_HTML.replace("%MSG%", '<p class="err">Noch kein Benutzer angelegt. Bitte in Home Assistant unter Add-on → Konfiguration → benutzer eintragen.</p>').replace("%NAME%", ""))
            else:
                self._html(LOGIN_HTML.replace("%MSG%", "").replace("%NAME%", ""))
            return False
        name = self._session()
        if not name:
            if path.startswith("/api/"):
                self._json({"error": "login"}, 401)
            else:
                self._redirect("login")
            return False
        self.user = users()[name.lower()][0]
        return True

    def _sumup_callback(self):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        tx = (qs.get("tx") or qs.get("foreign-tx-id") or [""])[0][:64]
        status = (qs.get("smp-status") or [""])[0]
        code = (qs.get("smp-tx-code") or [""])[0][:64]
        with lock:
            known = tx in state["sumup"]
            if known and status in ("success", "failed", "invalidstate"):
                state["sumup"][tx].update({"status": status, "code": code, "zeit": time.time()})
                save_state()
        ok = known and status == "success"
        self._html(SUMUP_PAGE.replace("%ICON%", "✓" if ok else "✕")
                   .replace("%TITLE%", "Zahlung erfolgreich" if ok else "Zahlung nicht erfolgt")
                   .replace("%TEXT%", "Zurück zur Lieferroute wechseln – die Rechnung kann jetzt gesendet werden." if ok
                            else "Zurück zur Lieferroute wechseln und es erneut versuchen."))

    def _do_login(self):
        ip = self._ip()
        n = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(min(n, 4096)).decode("utf-8", "replace"))
        name, pw = (form.get("name") or [""])[0].strip(), (form.get("passwort") or [""])[0]
        if too_many(ip):
            return self._html(LOGIN_HTML.replace("%MSG%", '<p class="err">Zu viele Fehlversuche – bitte 15 Minuten warten.</p>').replace("%NAME%", html.escape(name)), 429)
        u = users().get(name.lower())
        if u and hmac.compare_digest(u[1].encode(), pw.encode()):
            fails.pop(ip, None)
            return self._redirect("./", self._cookie(make_token(u[0]), SESSION_DAYS * 86400))
        fails.setdefault(ip, []).append(time.time())
        time.sleep(1)
        self._html(LOGIN_HTML.replace("%MSG%", '<p class="err">Benutzer oder Passwort falsch.</p>').replace("%NAME%", html.escape(name)), 401)

    # ---------- GET ----------
    def do_GET(self):
        path, qs = self._path()
        if not self._gate(path):
            return
        if path in ("/", "/index.html"):
            self._file("index.html", "text/html; charset=utf-8")
        elif path == "/api/fahrt":
            key = (self.user or "standard") + ("|" + qs["doc"][0][:32] if qs.get("doc") else "")
            with lock:
                self._json({"data": state.setdefault("fahrten", {}).get(key)})
        elif path in ("/pickerl", "/pickerl.html"):
            self._file("pickerl.html", "text/html; charset=utf-8")
        elif path == "/api/helfer":
            self._json(helfer.status())
        elif path == "/api/pickerl/lieferscheine":
            tag = (qs.get("tag") or [""])[0][:10]
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", tag):
                return self._json({"error": "Tag fehlt"}, 400)
            try:
                self._json({"lieferscheine": pickerl_lieferscheine(tag), "modus": helfer.modus})
            except OdooError as e:
                self._json({"error": "odoo", "message": e.msg}, 502)
        elif path == "/api/odoo/status":
            client, c = odoo_client()
            if not c["url"] or not c["key"]:
                return self._json({"ok": False, "eingerichtet": False, "sumup": bool(c["sumup_key"])})
            try:
                with odoo_lock:
                    st = client.status(c["bar"], c["karte"])
                st.update({"eingerichtet": True, "sumup": bool(c["sumup_key"]), "sumup_app": c["sumup_app"], "public_url": c["public_url"]})
                self._json(st)
            except OdooError as e:
                self._json({"ok": False, "eingerichtet": True, "fehler": e.msg, "sumup": bool(c["sumup_key"])})
        elif path == "/api/odoo/lieferungen":
            bis = (qs.get("bis") or [""])[0][:19] or time.strftime("%Y-%m-%d 23:59:59", time.gmtime())
            client, c = odoo_client()
            try:
                m = (qs.get("methoden") or [None])[0]
                methoden = None if m is None else [int(x) for x in m.split(",") if x.strip().isdigit()]
                ohne = (qs.get("ohne") or ["1"])[0] != "0"
                tag = (qs.get("tag") or [""])[0][:10]
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", tag):
                    tag = None
                with odoo_lock:
                    self._json({"lieferungen": client.lieferungen(bis, methoden, ohne, tag)})
            except OdooError as e:
                self._json({"error": "odoo", "message": e.msg}, 502)
        elif path == "/api/odoo/liefermethoden":
            client, c = odoo_client()
            try:
                with odoo_lock:
                    self._json({"verfuegbar": client.hat_liefermethoden(), "methoden": client.liefermethoden()})
            except OdooError as e:
                self._json({"error": "odoo", "message": e.msg}, 502)
        elif path in ("/api/odoo/positionen", "/api/odoo/produkte", "/api/odoo/bestellinfo"):
            client, c = odoo_client()
            try:
                with odoo_lock:
                    if path == "/api/odoo/positionen":
                        self._json(client.positionen(int((qs.get("sale") or ["0"])[0])))
                    elif path == "/api/odoo/bestellinfo":
                        self._json(client.bestellinfo(int((qs.get("partner") or ["0"])[0])))
                    else:
                        self._json({"produkte": client.produkte((qs.get("q") or [""])[0][:60])})
            except OdooError as e:
                self._json({"error": "odoo", "message": e.msg}, 502)
            except ValueError:
                self._json({"error": "ungültig"}, 400)
        elif path in ("/zentrale", "/zentrale.html"):
            self._file("zentrale.html", "text/html; charset=utf-8")
        elif path == "/api/touren":
            # Alle Touren: für die Zentrale und für „Kunde von anderem Fahrer übernehmen“
            now = time.time()
            with lock:
                namen = {ukey(u.get("name")): (u.get("name") or "").strip() for u in options().get("benutzer") or [] if (u.get("name") or "").strip()}
                for k in (state.get("touren") or {}):
                    namen.setdefault(k, k)
                namen.setdefault(ukey(self.user), self.user or "standard")
                out = []
                for k, name in sorted(namen.items()):
                    t = (state.get("touren") or {}).get(k) or {"ids": [], "odoo": {}, "tag": ""}
                    lv = next((v for v in live.values() if ukey(v.get("fahrer")) == k and now - v.get("_server", 0) < 900), None)
                    stops = [{"id": i, "name": state["kunden"][i].get("name") or state["kunden"][i].get("adresse") or i,
                              "adresse": state["kunden"][i].get("adresse") or ""} for i in t.get("ids") or [] if i in state["kunden"]]
                    out.append({"user": name, "ich": k == ukey(self.user), "zentrale": is_zentrale(name), "tag": t.get("tag") or "", "stops": stops,
                                "fahrt": ({"fahrzeug": lv.get("fahrzeug"), "pos": lv.get("pos"), "phase": lv.get("phase"),
                                           "stops": [{"id": x.get("id"), "t": x.get("t"), "st": x.get("st"), "eta": x.get("eta")} for x in lv.get("stops") or []]} if lv else None),
                                "offen": [{"id": b["id"], "art": b["art"], "namen": b["namen"], "von": b["von"], "zeit": b["zeit"]} for b in (state.get("befehle") or {}).get(k) or []]})
                self._json({"touren": out, "zentrale": is_zentrale(self.user), "log": list(reversed(state.get("befehl_log") or []))[:15], "jetzt": now})
        elif path == "/api/zentrale":
            now = time.time()
            with lock:
                out = [{**v, "alter": round(now - v.get("_server", now))} for v in live.values()]
            for v in out:
                v["kuehlbox"] = temp_for(v["fahrzeug"])
            out.sort(key=lambda v: v.get("fahrzeug") or "")
            o = options()
            self._json({"fahrzeuge": out, "depot": {"lat": 47.4440585, "lon": 16.1733236},
                        "temp_max": o.get("kuehlbox_max_grad", 4), "jetzt": now})
        elif path in ("/api/kuehlkurve", "/api/kuehlkurve.csv"):
            fz = (qs.get("fahrzeug") or [""])[0][:40]
            try:
                von = int((qs.get("von") or ["0"])[0]); bis = int((qs.get("bis") or [str(int(time.time()) + 600)])[0])
            except ValueError:
                return self._json({"error": "ungültig"}, 400)
            d = kurve_laden(fz)
            pts = [[k, v] for k, v in sorted(d.items()) if von <= k <= bis]
            if path.endswith(".csv"):
                lines = ["Fahrzeug;Datum;Uhrzeit;Temperatur °C"] + [
                    f"{fz};{time.strftime('%d.%m.%Y', time.localtime(k))};{time.strftime('%H:%M', time.localtime(k))};{str(v).replace('.', ',')}" for k, v in pts]
                body = ("\ufeff" + "\r\n".join(lines) + "\r\n").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="kuehlkurve-{fz}.csv"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self._json({"fahrzeug": fz, "punkte": pts, "letzter": max(d) if d else None, "max": options().get("kuehlbox_max_grad", 4)})
        elif path == "/api/temp":
            fz = (qs.get("fahrzeug") or [self.user or ""])[0][:40]
            self._json({"kuehlbox": temp_for(fz), "eingerichtet": fz in kuehlboxen(), "max": options().get("kuehlbox_max_grad", 4)})
        elif path == "/api/govee/geraete":
            try:
                r = govee_req("/router/api/v1/user/devices")
                self._json({"geraete": [{"modell": d.get("sku"), "geraet": d.get("device"), "name": d.get("deviceName")} for d in (r.get("data") or [])]})
            except Exception as e:
                self._json({"error": "govee", "message": str(e)[:200]}, 502)
        elif path.startswith("/api/tile/"):
            return self._tile(path)
        elif path == "/api/sumup/link":
            _, c = odoo_client()
            if not c["sumup_key"]:
                return self._json({"error": "sumup", "message": "SumUp-Partnerschlüssel fehlt in der Add-on-Konfiguration."}, 400)
            q = (qs.get("q") or [""])[0].replace("__KEY__", urllib.parse.quote(c["sumup_key"]))
            self._json({"url": "sumupmerchant://pay/1.0?" + q})
        elif path.startswith("/api/sumup/"):
            tx = path[len("/api/sumup/"):][:64]
            with lock:
                self._json(state["sumup"].get(tx) or {"status": "unbekannt"})
        elif path == "/api/version":
            self._json({"version": state["version"]})
        elif path == "/api/state":
            with lock:
                t = tour_of(self.user)
                self._json({"version": state["version"], "kunden": state["kunden"], "tour": t["ids"],
                            "tour_odoo": t.get("odoo") or {}, "tour_tag": t.get("tag") or "", "user": self.user, "public": self.public,
                            "zentrale": is_zentrale(self.user), "befehle": (state.get("befehle") or {}).get(ukey(self.user)) or [],
                            "temp_max": options().get("kuehlbox_max_grad", 4)})
        elif path == "/api/export":
            with lock:
                self._json({"kunden": state["kunden"], "tour": tour_of(self.user)["ids"], "exportiert": time.strftime("%Y-%m-%d %H:%M")})
        elif path == "/api/geocode":
            q = (qs.get("q") or [""])[0].strip()
            if not q:
                return self._json({"error": "q fehlt"}, 400)
            with lock:
                hit = state["geo"].get(q)
            if hit:
                return self._json(hit)
            key = tomtom_key()
            if not key:
                return self._json({"error": "no_key"}, 400)
            try:
                g = geocode(q, key)
            except TomTomError as e:
                return self._json({"error": f"TomTom {e.status}: {e.msg}"}, 502)
            if g:
                with lock:
                    state["geo"][q] = g
                    save_state()
            self._json(g or {"lat": None})
        else:
            self._json({"error": "nicht gefunden"}, 404)

    # ---------- PUT ----------
    def do_PUT(self):
        path, qs = self._path()
        if not self._gate(path):
            return
        try:
            body = self._body()
        except Exception:
            return self._json({"error": "ungültige Daten"}, 400)
        if path.startswith("/api/kunden/"):
            kid = urllib.parse.unquote(path[len("/api/kunden/"):])
            if not kid or len(kid) > 64 or not isinstance(body, dict):
                return self._json({"error": "ungültig"}, 400)
            with lock:
                state["kunden"][kid] = body
                state["version"] += 1
                save_state()
                return self._json({"version": state["version"]})
        if path == "/api/fahrt":
            if not isinstance(body, dict):
                return self._json({"error": "ungültig"}, 400)
            with lock:
                key = (self.user or "standard") + ("|" + qs["doc"][0][:32] if qs.get("doc") else "")
                state.setdefault("fahrten", {})[key] = body
                save_state()
            return self._json({"ok": True})
        if path == "/api/live":
            if not isinstance(body, dict):
                return self._json({"error": "ungültig"}, 400)
            name = str(body.get("fahrzeug") or self.user or "Fahrzeug")[:40]
            body["fahrzeug"], body["fahrer"], body["_server"] = name, self.user, time.time()
            raw = json.dumps(body)
            if len(raw) > 200000:
                return self._json({"error": "zu groß"}, 413)
            with lock:
                if body.get("phase") == "ende":
                    live.pop(name, None)
                else:
                    live[name] = body
            return self._json({"ok": True, "kuehlbox": temp_for(name)})
        if path == "/api/befehl" and isinstance(body, dict):
            art, an = str(body.get("art") or ""), str(body.get("an") or "").strip()
            ids = [i for i in body.get("ids") or [] if isinstance(i, str)][:40]
            zen = is_zentrale(self.user)
            if not an or not ids or art not in ("ende", "entfernen", "hinzu", "geben", "uebernehmen"):
                return self._json({"error": "ungültig"}, 400)
            if not zen and art != "uebernehmen":
                return self._json({"error": "verboten", "message": "Nur die Zentrale darf fremde Touren ändern."}, 403)
            with lock:
                quelle = (state.get("touren") or {}).get(ukey(an)) or {}
                odoo = {i: quelle.get("odoo", {}).get(i) for i in ids if quelle.get("odoo", {}).get(i)}
                if art == "geben":
                    an2 = str(body.get("an2") or "").strip()
                    if not an2 or ukey(an2) == ukey(an):
                        return self._json({"error": "ungültig"}, 400)
                    b = befehl_neu(an, self.user, True, "entfernen", ids, odoo, {"an": an2, "zentrale": True, "auto": False})
                elif art == "uebernehmen":
                    if ukey(an) == ukey(self.user):
                        return self._json({"error": "ungültig"}, 400)
                    b = befehl_neu(an, self.user, False, "entfernen", ids, odoo, {"an": self.user or "standard", "zentrale": False, "auto": True})
                else:
                    b = befehl_neu(an, self.user, True, art, ids, body.get("odoo") if isinstance(body.get("odoo"), dict) else {})
                if not b:
                    return self._json({"error": "ungültig", "message": "Kunde nicht gefunden."}, 400)
                state["version"] += 1
                save_state()
                return self._json({"ok": True, "id": b["id"]})
        if path == "/api/befehl/antwort" and isinstance(body, dict):
            with lock:
                meine = (state.get("befehle") or {}).get(ukey(self.user)) or []
                b = next((x for x in meine if x["id"] == body.get("id")), None)
                if not b:
                    return self._json({"ok": True, "unbekannt": True})
                meine.remove(b)
                ok = bool(body.get("ok"))
                befehl_log(b, "übernommen" if ok else "abgelehnt", body.get("grund") or "")
                f = b.get("folge")
                if ok and f and f.get("an"):
                    befehl_neu(f["an"], b["von"], f.get("zentrale"), "hinzu", b["ids"], b.get("odoo") or {}, None, f.get("auto"))
                state["version"] += 1
                save_state()
                return self._json({"ok": True})
        if path == "/api/tour":
            ids = body.get("ids") if isinstance(body, dict) else None
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                return self._json({"error": "ungültig"}, 400)
            with lock:
                t = tour_of(self.user)
                t["ids"] = ids
                if isinstance(body.get("odoo"), dict):
                    t["odoo"] = body["odoo"]
                if isinstance(body.get("tag"), str) and re.fullmatch(r"(\d{4}-\d{2}-\d{2})?", body["tag"]):
                    t["tag"] = body["tag"]
                state["version"] += 1
                save_state()
                return self._json({"version": state["version"]})
        self._json({"error": "nicht gefunden"}, 404)

    # ---------- DELETE ----------
    def do_DELETE(self):
        path, _ = self._path()
        if not self._gate(path):
            return
        if path.startswith("/api/kunden/"):
            kid = urllib.parse.unquote(path[len("/api/kunden/"):])
            with lock:
                state["kunden"].pop(kid, None)
                state["tour"] = [i for i in state["tour"] if i != kid]
                for t in (state.get("touren") or {}).values():
                    t["ids"] = [i for i in t.get("ids") or [] if i != kid]
                    (t.get("odoo") or {}).pop(kid, None)
                state["version"] += 1
                save_state()
                return self._json({"version": state["version"]})
        self._json({"error": "nicht gefunden"}, 404)

    # ---------- POST ----------
    def do_POST(self):
        path, _ = self._path()
        if not self._gate(path):
            return
        if path == "/api/kuehlkurve":
            try:
                b = self._body()
                fz = str(b.get("fahrzeug") or self.user or "Fahrzeug")[:40]
                pts = b.get("punkte") or []
                if not isinstance(pts, list) or len(pts) > 20000:
                    raise ValueError
            except Exception:
                return self._json({"error": "ungültige Daten"}, 400)
            neu, letzter = kurve_speichern(fz, pts)
            return self._json({"ok": True, "neu": neu, "letzter": letzter, "kuehlbox": temp_for(fz)})
        if path in ("/api/pickerl/scan", "/api/pickerl/entfernen"):
            try:
                b = self._body()
                pid = int(b.get("picking_id"))
            except Exception:
                return self._json({"error": "ungültige Daten"}, 400)
            try:
                if path == "/api/pickerl/scan":
                    roh = str(b.get("code") or "")[:40]
                    if helfer.modus == "aktiv":
                        zeile = helfer.pickerl_scan(pid, roh)
                    else:      # alter Odoo-Code ist noch aktiv: Odoo bucht selbst
                        helfer.pickerl_lesen(roh)
                        helfer.c("stock.picking", "write", ids=[pid], vals={"x_pickerl_scan": roh})
                        zeile = "an Odoo übergeben"
                    return self._json({"ok": True, "zeile": zeile})
                zeile = str(b.get("zeile") or "")
                p = helfer.c("stock.picking", "read", ids=[pid], fields=["x_pickerl_log"])[0]
                rest = (p.get("x_pickerl_log") or "").split("\n")
                if zeile in rest:
                    rest.remove(zeile)
                log = "\n".join(rest)
                helfer.c("stock.picking", "write", ids=[pid], vals={"x_pickerl_log": log})
                helfer.pickerl_summen(pid, log)
                return self._json({"ok": True})
            except ValueError as e:
                return self._json({"ok": False, "error": str(e)}, 400)
            except OdooError as e:
                return self._json({"ok": False, "error": e.msg}, 502)
        if path in ("/api/odoo/liefern", "/api/odoo/rechnung", "/api/sumup/start", "/api/odoo/menge", "/api/odoo/bestellung", "/api/odoo/notiz"):
            return self._odoo_post(path)
        if path != "/api/route":
            return self._json({"error": "nicht gefunden"}, 404)
        try:
            body = self._body()
            locs = body.get("locations") or []
            if not (2 <= len(locs) <= 150):
                raise ValueError
        except Exception:
            return self._json({"error": "ungültige Daten"}, 400)
        key = tomtom_key()
        if not key:
            return self._json({"error": "no_key"}, 400)
        try:
            legs = route(locs, body.get("departAt"), key)
        except TomTomError as e:
            # Abfahrt in der Vergangenheit o. Ä.: einmal ohne Zeitangabe versuchen
            if e.status == 400 and body.get("departAt"):
                try:
                    legs = route(locs, None, key)
                except TomTomError as e2:
                    return self._json({"error": f"TomTom {e2.status}: {e2.msg}"}, 502)
            else:
                return self._json({"error": f"TomTom {e.status}: {e.msg}"}, 502)
        self._json({"legs": legs})


def _odoo_post(self, path):
    try:
        b = self._body()
    except Exception:
        return self._json({"error": "ungültige Daten"}, 400)
    if path == "/api/sumup/start":
        tx = str(b.get("tx") or "")[:64]
        if len(tx) < 16:
            return self._json({"error": "ungültig"}, 400)
        with lock:
            state["sumup"][tx] = {"status": "offen", "betrag": b.get("betrag"), "zeit": time.time()}
            # alte Einträge (älter als 3 Tage) entfernen
            for k in [k for k, v in state["sumup"].items() if time.time() - v.get("zeit", 0) > 3 * 86400]:
                state["sumup"].pop(k, None)
            save_state()
        return self._json({"ok": True})
    op = str(b.get("op") or "")[:120]
    if not op:
        return self._json({"error": "op fehlt"}, 400)
    with lock:
        done = state["odoo_ops"].get(op)
    if done:
        return self._json({**done, "wiederholt": True})
    client, c = odoo_client()
    try:
        with odoo_lock:
            if path == "/api/odoo/menge":
                res = client.menge_aendern(int(b["sale_id"]), dict(b.get("mengen") or {}), str(b.get("grund") or "")[:300])
            elif path == "/api/odoo/bestellung":
                res = client.neue_bestellung(int(b["partner_id"]), list(b.get("positionen") or []), str(b.get("datum") or "")[:19],
                                             str(b.get("notiz") or "")[:1000], c["buero"], str(b.get("vorlage") or "")[:60])
            elif path == "/api/odoo/notiz":
                text = str(b.get("text") or "").strip()[:2000]
                if not text:
                    return self._json({"error": "text fehlt"}, 400)
                res = client.notiz(int(b["partner_id"]), text, str(b.get("art") or ""), c["buero"])
            elif path == "/api/odoo/liefern":
                pid = b.get("picking_id")
                sid = b.get("sale_id")
                if isinstance(pid, str) and pid.startswith("S"):       # Auftrag ohne Lieferschein
                    sid, pid = int(pid[1:]), None
                res = client.liefern(int(pid) if pid else None, b.get("leergut") or "", b.get("bestand") or "", bool(b.get("mail", False)),
                                     str(b.get("kuehlbox") or "")[:120], int(sid) if sid else None, str(b.get("fahrzeug") or "")[:40], bool(b.get("nachtrag", False)))
            else:
                zahlung = b.get("zahlung")
                if zahlung not in ("bar", "karte", "ueberweisung"):
                    return self._json({"error": "zahlung fehlt"}, 400)
                hinweis = ""
                if zahlung == "bar":
                    hinweis = "Bar bezahlt bei Lieferung."
                elif zahlung == "karte":
                    tx = str(b.get("sumup_tx") or "")
                    with lock:
                        su = dict(state["sumup"].get(tx) or {})
                    if su.get("status") != "success" and not b.get("karte_manuell"):
                        return self._json({"error": "odoo", "message": "Kartenzahlung noch nicht bestätigt."}, 409)
                    hinweis = "Mit Karte bezahlt (SumUp" + (" " + su["code"] if su.get("code") else "") + \
                              (", manuell bestätigt" if su.get("status") != "success" else "") + ")."
                res = client.rechnung(int(b["sale_id"]), zahlung, c["bar"], c["karte"], hinweis, bool(b.get("senden", False)))
    except OdooError as e:
        return self._json({"error": "odoo", "message": e.msg}, 502)
    except (KeyError, ValueError, TypeError):
        return self._json({"error": "ungültige Daten"}, 400)
    res["ok"] = True
    with lock:
        state["odoo_ops"][op] = res
        if len(state["odoo_ops"]) > 3000:
            for k in list(state["odoo_ops"])[:500]:
                state["odoo_ops"].pop(k, None)
        save_state()
    self._json(res)


Handler._odoo_post = _odoo_post


def _tile(self, path):
    try:
        z, x, y = (int(v) for v in path[len("/api/tile/"):].replace(".png", "").split("/"))
        if not (0 <= z <= 18 and 0 <= x < 2 ** z and 0 <= y < 2 ** z):
            raise ValueError
    except ValueError:
        return self._json({"error": "ungültig"}, 400)
    k = (z, x, y)
    with lock:
        img = tiles.get(k)
    if img is None:
        key = tomtom_key()
        if not key:
            return self._json({"error": "no_key"}, 400)
        url = f"{TOMTOM_BASE}/map/1/tile/basic/main/{z}/{x}/{y}.png?key={urllib.parse.quote(key)}&view=Unified&language=de-DE"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Lieferroute"}), timeout=15) as r:
                img = r.read()
        except Exception:
            return self._json({"error": "kachel"}, 502)
        with lock:
            tiles[k] = img
            tiles_order.append(k)
            while len(tiles_order) > 1500:
                tiles.pop(tiles_order.pop(0), None)
    self.send_response(200)
    self.send_header("Content-Type", "image/png")
    self.send_header("Cache-Control", "public, max-age=604800")
    self.send_header("Content-Length", str(len(img)))
    self.end_headers()
    self.wfile.write(img)


Handler._tile = _tile


SUMUP_PAGE = """<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Zahlung</title><style>body{font:18px/1.5 system-ui,sans-serif;margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#1F4A40;color:#fff;text-align:center;padding:20px}
.b{font-size:3rem}</style></head><body><div><div class="b">%ICON%</div><h1>%TITLE%</h1><p>%TEXT%</p></div></body></html>"""


# ---------- Kühlbox-Temperatur über Govee (WLAN-Fühler, z. B. H5179) ----------
def govee_req(path, payload=None):
    key = (options().get("govee_api_key") or "").strip()
    if not key:
        raise RuntimeError("Govee-API-Schlüssel fehlt")
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(GOVEE_BASE + path, data=data, method="POST" if data else "GET",
                                 headers={"Govee-API-Key": key, "Content-Type": "application/json", "User-Agent": "Lieferroute"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def kuehlboxen():
    out = {}
    for k in options().get("kuehlboxen") or []:
        f, g = (k.get("fahrzeug") or "").strip(), (k.get("govee_geraet") or "").strip()
        if f and g:
            out[f] = (g, (k.get("govee_modell") or "H5179").strip())
    return out


def govee_poll_once():
    for fz, (dev, sku) in kuehlboxen().items():
        t = temps.setdefault(fz, {})
        try:
            r = govee_req("/router/api/v1/device/state", {"requestId": secrets.token_hex(8), "payload": {"sku": sku, "device": dev}})
            caps = {c.get("instance"): (c.get("state") or {}).get("value") for c in ((r.get("payload") or {}).get("capabilities") or [])}
            v = caps.get("sensorTemperature")
            if isinstance(v, dict):
                v = v.get("currentTemperature")
            if v in (None, ""):
                raise RuntimeError(r.get("msg") or "kein Messwert")
            c = round((float(v) - 32) * 5 / 9, 1)     # Govee liefert °F
            now = time.time()
            with lock:
                if t.get("c") != c:
                    t["seit"] = now
                t.update({"c": c, "abgefragt": now, "online": caps.get("online") is not False, "fehler": ""})
        except Exception as e:
            with lock:
                t.update({"fehler": str(e)[:120], "abgefragt": time.time()})


def govee_loop():
    while True:
        try:
            if (options().get("govee_api_key") or "").strip() and kuehlboxen():
                govee_poll_once()
        except Exception as e:
            print("Govee:", e)
        time.sleep(int(os.environ.get("GOVEE_INTERVAL", "60")))


# ---------- Kühlkurve (Ruuvi-Logger über das Handy) ----------
KURVEN_DIR = os.path.join(DATA_DIR, "kuehlkurven")
kurven_lock = threading.Lock()


def _kfile(fz):
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in fz)[:40] or "fahrzeug"
    return os.path.join(KURVEN_DIR, safe + ".json")


def kurve_laden(fz):
    try:
        with open(_kfile(fz), encoding="utf-8") as f:
            return {int(k): v for k, v in json.load(f).items()}
    except Exception:
        return {}


def kurve_speichern(fz, punkte):
    """punkte = [[unix_s, °C], ...] – doppelte Zeitpunkte werden zusammengeführt, älter als 2 Jahre verworfen."""
    now = time.time()
    with kurven_lock:
        d = kurve_laden(fz)
        neu = 0
        for p in punkte:
            try:
                ts, c = int(p[0]), round(float(p[1]), 2)
            except (TypeError, ValueError, IndexError):
                continue
            if not (now - 2 * 365 * 86400 < ts < now + 600) or not (-40 <= c <= 85):
                continue
            if ts not in d:
                neu += 1
            d[ts] = c
        grenze = now - 2 * 365 * 86400
        d = {k: v for k, v in d.items() if k > grenze}
        os.makedirs(KURVEN_DIR, exist_ok=True)
        tmp = _kfile(fz) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({str(k): v for k, v in sorted(d.items())}, f)
        os.replace(tmp, _kfile(fz))
    if d:
        last = max(d)
        with lock:
            t = temps.setdefault(fz, {})
            if last >= (t.get("abgefragt") or 0):
                if t.get("c") != d[last]:
                    t["seit"] = last
                t.update({"c": d[last], "abgefragt": last, "online": True, "fehler": "", "quelle": "ruuvi"})
    return neu, (max(d) if d else None)


def temp_for(fz):
    with lock:
        t = dict(temps.get(fz) or {})
    if "c" not in t:
        return None
    now = time.time()
    return {"c": t["c"], "seit": t.get("seit"), "abgefragt": t.get("abgefragt"), "online": t.get("online", True), "fehler": t.get("fehler", ""),
            "alter": round(now - (t.get("abgefragt") or now)), "unveraendert": round(now - (t.get("seit") or now))}


def main():
    os.environ.setdefault("TZ", "Europe/Vienna")
    try:
        time.tzset()
    except AttributeError:
        pass
    os.makedirs(DATA_DIR, exist_ok=True)
    load_state()
    print(f"Lieferroute läuft auf Port {PORT} – {len(state['kunden'])} Kunden gespeichert")
    if not tomtom_key():
        print("Hinweis: Noch kein TomTom-Schlüssel in der Add-on-Konfiguration eingetragen.")
    class PublicHandler(Handler):
        public = True
    pub = ThreadingHTTPServer(("0.0.0.0", PUBLIC_PORT), PublicHandler)
    threading.Thread(target=pub.serve_forever, daemon=True).start()
    print(f"Web-App (mit Login) auf Port {PUBLIC_PORT} – {len(users())} Benutzer angelegt")
    threading.Thread(target=govee_loop, daemon=True).start()
    helfer.start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
