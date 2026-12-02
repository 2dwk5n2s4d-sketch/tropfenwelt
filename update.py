#!/usr/bin/env python3
"""Holt die neueste Tropfenwelt aus dem GitHub-Repository in den Ordner www/tropfenwelt.
Laeuft stuendlich ueber eine Home-Assistant-Automation. Wird nur ersetzt, wenn die
heruntergeladene Datei vollstaendig und neu ist."""
import hashlib, os, sys, urllib.request

RAW = "https://raw.githubusercontent.com/2dwk5n2s4d-sketch/tropfenwelt/main/"
ZIEL = "/config/www/tropfenwelt/"
DATEIEN = ["fischgaertnerei-tropfenwelt.html", "update.py", "setup.py"]
MIN = {"fischgaertnerei-tropfenwelt.html": 1_000_000, "update.py": 500}

def hole(name):
    req = urllib.request.Request(RAW + name, headers={"User-Agent": "tropfenwelt-update"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()

def main():
    os.makedirs(ZIEL, exist_ok=True)
    geaendert = []
    for name in DATEIEN:
        try:
            neu = hole(name)
        except Exception as e:
            print("Fehler beim Laden von", name, e); continue
        if len(neu) < MIN.get(name, 1):
            print("zu klein, uebersprungen:", name, len(neu)); continue
        if name.endswith(".html") and not neu.lstrip().startswith(b"<!DOCTYPE"):
            print("kein HTML, uebersprungen:", name); continue
        pfad = ZIEL + name
        alt = open(pfad, "rb").read() if os.path.exists(pfad) else b""
        if hashlib.md5(alt).hexdigest() == hashlib.md5(neu).hexdigest():
            continue
        tmp = pfad + ".neu"
        with open(tmp, "wb") as f:
            f.write(neu)
        os.replace(tmp, pfad)
        geaendert.append(name)
    print("aktualisiert:", geaendert if geaendert else "nichts")
    instagram()

def instagram():
    """Schreibt die Kurzcodes der neuesten Instagram-Beitraege nach instagram.json (fuer die Video-Ansicht).
    Klappt der Abruf nicht, bleibt die vorhandene Liste unveraendert."""
    import json, re
    try:
        req = urllib.request.Request("https://www.instagram.com/fischgaertnerei/embed/", headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
            "Accept-Language": "de-AT,de;q=0.9"})
        with urllib.request.urlopen(req, timeout=40) as r:
            html = r.read().decode("utf-8", "replace")
        codes = []
        for c in re.findall(r'\\?"shortcode\\?":\\?"([A-Za-z0-9_-]{6,20})\\?"', html):
            if c not in codes:
                codes.append(c)
        if not codes:
            print("Instagram: keine Beitraege gefunden, Liste bleibt"); return
        with open(ZIEL + "instagram.json.neu", "w") as f:
            json.dump(codes[:12], f)
        os.replace(ZIEL + "instagram.json.neu", ZIEL + "instagram.json")
        print("Instagram:", len(codes[:12]), "Beitraege")
    except Exception as e:
        print("Instagram: Abruf nicht moeglich, Liste bleibt (%s)" % e)

if __name__ == "__main__":
    sys.exit(main())
