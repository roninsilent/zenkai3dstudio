#!/usr/bin/env python3
"""Zenkai3D · el pont de les impressores.

Un sol servei per a una màquina de casa: escolta les impressores Bambu Lab
per la xarxa local, guarda l'inventari de filament i el serveix per web.
Mentre una peça s'imprimeix, l'inventari mostra el que porta gastat cada
bobina; quan acaba, ho descompta. Res de Google ni de Drive pel mig.

  /                l'inventari (la mateixa pàgina de sempre)
  /pont            la gestió: impressores, ranures, registre

Només fa servir la biblioteca estàndard de Python 3.9 o més nou.

  python3 pont.py --dades /var/lib/zenkai-pont --port 8080
"""

import argparse
import collections
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import socket
import socketserver
import sys
import threading
import time
import urllib.parse

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
from bambu import Impressora  # noqa: E402
from magatzem import Magatzem, NOM_INVENTARI, NOM_IMPRESSORES  # noqa: E402

# on són els fitxers de la web: instal·lat, a web/; des del repositori, a l'arrel
WEB = [os.path.join(AQUI, "web"), AQUI, os.path.dirname(AQUI)]
TIPUS = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".png": "image/png"}


def fitxer_web(nom):
    for d in WEB:
        c = os.path.join(d, nom)
        if os.path.isfile(c):
            return c
    return None


def nav_local(cos):
    """La barra de dalt de les eines, però només amb el que hi ha al pont."""
    txt = cos.decode("utf-8")
    txt = re.sub(r"var ZEINES = \[.*?\];",
                 'var ZEINES = [\n  ["inventari.html", "Inventari", "filament"],\n  ["pont", "Impressores", "el pont"]\n];',
                 txt, count=1, flags=re.S)
    return txt.encode("utf-8")

VERSIO = "2.0"


# ---------------------------------------------------------------- registre

class Registre:
    def __init__(self, n=300):
        self.linies = collections.deque(maxlen=n)
        self.lock = threading.Lock()

    def __call__(self, text, nivell="info"):
        with self.lock:
            self.linies.append({"t": time.time(), "text": text, "nivell": nivell})
        print(time.strftime("%Y-%m-%d %H:%M:%S"), nivell.upper(), text, flush=True)

    def tot(self, n=80):
        with self.lock:
            return list(self.linies)[-n:][::-1]


# ---------------------------------------------------------------- configuració

class Config:
    def __init__(self, carpeta):
        self.carpeta = carpeta
        self.cami = os.path.join(carpeta, "config.json")
        self.cami_feines = os.path.join(carpeta, "feines.json")
        self.lock = threading.Lock()
        self.d = {"impressores": [], "contrasenya": "", "secret": ""}
        if os.path.exists(self.cami):
            with open(self.cami, encoding="utf-8") as f:
                self.d.update(json.load(f))
        if not self.d.get("secret"):
            self.d["secret"] = secrets.token_hex(24)
            self.desa()

    def desa(self):
        with self.lock:
            os.makedirs(self.carpeta, exist_ok=True)
            tmp = self.cami + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.d, f, ensure_ascii=False, indent=2)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.cami)

    def feines(self):
        try:
            with open(self.cami_feines, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def desa_feines(self, feines):
        tmp = self.cami_feines + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(feines, f, ensure_ascii=False)
            os.replace(tmp, self.cami_feines)
        except OSError:
            pass


def hash_contrasenya(text, sal=None):
    sal = sal or secrets.token_hex(8)
    h = hashlib.pbkdf2_hmac("sha256", text.encode("utf-8"), sal.encode(), 200000).hex()
    return sal + "$" + h


def contrasenya_bona(text, desada):
    try:
        sal, _ = desada.split("$", 1)
    except ValueError:
        return False
    return hmac.compare_digest(hash_contrasenya(text, sal), desada)


def ip_local():
    """L'adreça d'aquesta màquina a la xarxa de casa (no envia res enlloc)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 9))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return socket.gethostname()


# ---------------------------------------------------------------- impressores a la xarxa

MODELS = {"BL-P001": "X1 Carbon", "BL-P002": "X1", "C13": "X1E", "C11": "P1P", "C12": "P1S",
          "N1": "A1 mini", "N2S": "A1", "O1D": "H2D", "O1S": "H2S", "N7": "P2S"}


class Descobridor(threading.Thread):
    """Les Bambu anuncien a la xarxa qui són (SSDP pel port 2021): IP, número
    de sèrie, model i nom. Així no cal buscar-ho a la pantalla."""

    def __init__(self, registre, port=2021):
        super().__init__(daemon=True)
        self.registre = registre
        self.port = port
        self.vistes = {}
        self.lock = threading.Lock()

    def run(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("", self.port))
        except OSError as e:
            self.registre("No puc escoltar els anuncis de les impressores (port %d): %s" % (self.port, e), "error")
            return
        while True:
            try:
                dades, origen = s.recvfrom(4096)
            except OSError:
                time.sleep(5)
                continue
            self.llegeix(dades.decode("utf-8", "replace"), origen[0])

    def llegeix(self, text, ip_origen):
        caps = {}
        for linia in text.split("\r\n"):
            k, _, v = linia.partition(":")
            if v:
                caps[k.strip().lower()] = v.strip()
        serial = caps.get("usn", "")
        if not serial or "bambu" not in text.lower():
            return
        model = caps.get("devmodel.bambu.com", "")
        with self.lock:
            self.vistes[serial] = {
                "serial": serial, "ip": caps.get("location") or ip_origen,
                "nom": caps.get("devname.bambu.com") or serial,
                "model": MODELS.get(model, model), "t": time.time(),
            }

    def llista(self):
        ara = time.time()
        with self.lock:
            return [dict(v) for v in self.vistes.values() if ara - v["t"] < 900]


# ---------------------------------------------------------------- el pont

class Pont:
    def __init__(self, config, registre, port_mqtt=8883, port_ftp=990, port_web=8080):
        self.config = config
        self.registre = registre
        self.port_web = port_web
        self.port_mqtt = port_mqtt
        self.port_ftp = port_ftp
        self.magatzem = Magatzem(config.carpeta)
        self.impressores = {}
        self.lock = threading.Lock()
        self.desperta = threading.Event()
        self.arrencat = time.time()
        self._feines_t = 0
        self._darrer = (None, 0.0)     # (el que es va apuntar, quan)
        self.descobridor = Descobridor(registre)
        self.descobridor.start()
        feines = config.feines()
        for cfg in config.d["impressores"]:
            self._engega(cfg, feines.get(cfg["serial"]))
        threading.Thread(target=self._bucle, daemon=True).start()

    # ---------- impressores ----------
    def _engega(self, cfg, feina=None):
        imp = Impressora(cfg, self.registre, self._ha_canviat, feina,
                         port_mqtt=self.port_mqtt, port_ftp=self.port_ftp)
        self.impressores[cfg["serial"]] = imp
        imp.start()

    def _ha_canviat(self, imp):
        self.desperta.set()

    def desa_impressora(self, dades):
        serial = re.sub(r"\s+", "", str(dades.get("serial") or "")).upper()
        ip = str(dades.get("ip") or "").strip()
        nom = str(dades.get("nom") or "").strip() or serial
        codi = str(dades.get("codi") or "").strip()
        antic = str(dades.get("antic") or "").strip().upper()
        if not serial or not ip:
            raise ValueError("Calen el número de sèrie i l'adreça IP.")
        with self.lock:
            llista = self.config.d["impressores"]
            vella = next((x for x in llista if x["serial"] in (antic or serial, serial)), None)
            if not codi:
                if not vella:
                    raise ValueError("Cal el codi d'accés de la impressora.")
                codi = vella["codi"]
            nova = {"serial": serial, "nom": nom, "ip": ip, "codi": codi}
            if vella:
                llista[llista.index(vella)] = nova
                imp = self.impressores.pop(vella["serial"], None)
                if imp:
                    imp.atura()
            else:
                llista.append(nova)
            self.config.desa()
            self._engega(nova)
        self.registre("Impressora desada: %s (%s)" % (nom, ip))

    def esborra_impressora(self, serial):
        with self.lock:
            llista = self.config.d["impressores"]
            self.config.d["impressores"] = [x for x in llista if x["serial"] != serial]
            self.config.desa()
            imp = self.impressores.pop(serial, None)
            if imp:
                imp.atura()
        self.registre("Impressora treta: %s" % serial)

    def reconnecta(self, serial):
        with self.lock:
            cfg = next((x for x in self.config.d["impressores"] if x["serial"] == serial), None)
            imp = self.impressores.pop(serial, None)
            feina = imp.feina_per_desar() if imp else None
            if imp:
                imp.atura()
            if cfg:
                self._engega(cfg, feina)

    # ---------- el que passa a les impressores, al magatzem ----------
    def _bucle(self):
        while True:
            self.desperta.wait(5)
            self.desperta.clear()
            ara = time.time()
            self._desa_feines(ara)
            self._segueix_ips()
            snaps = [imp.per_inventari() for imp in list(self.impressores.values())]
            clau = json.dumps(snaps, sort_keys=True)
            # s'apunta quan canvia alguna cosa, i cada minut per dir que encara hi és
            if clau == self._darrer[0] and ara - self._darrer[1] < 60:
                continue
            try:
                g = self.magatzem.actualitza(snaps, ara, pont=self.adreca())
            except (OSError, ValueError) as e:
                self.registre("No he pogut desar l'estat: %s" % e, "error")
                continue
            self._darrer = (clau, ara)
            if g:
                self.registre("He descomptat %.1f g de les bobines" % g)

    def adreca(self):
        return {"web": "http://%s:%d/pont" % (ip_local(), self.port_web), "versio": VERSIO}

    def carrega(self, serial, ranura, uid):
        """Posa una bobina de l'inventari a una ranura (o la treu)."""
        err = self.magatzem.carrega(serial, ranura, uid or None)
        if err:
            return False, err
        imp = self.impressores.get(serial)
        nom = imp.cfg.get("nom") if imp else serial
        b = next((x for x in self.magatzem.resum()["bobines"] if x["uid"] == uid), None)
        self.registre("%s · %s: %s" % (nom, ranura, ("%s %s" % (b["nom"], b["material"])) if b else "buida"))
        self.desperta.set()
        return True, None

    def _segueix_ips(self):
        """Si el router dona una altra IP a una impressora, la segueixo."""
        for v in self.descobridor.llista():
            with self.lock:
                cfg = next((x for x in self.config.d["impressores"] if x["serial"] == v["serial"]), None)
                if not cfg or not v.get("ip") or cfg.get("ip") == v["ip"]:
                    continue
                antiga, cfg["ip"] = cfg["ip"], v["ip"]
                self.config.desa()
                imp = self.impressores.pop(cfg["serial"], None)
                feina = imp.feina_per_desar() if imp else None
                if imp:
                    imp.atura()
                self._engega(cfg, feina)
            self.registre("%s ha canviat d'IP: %s → %s" % (cfg.get("nom"), antiga, v["ip"]))

    def _desa_feines(self, ara):
        if ara - self._feines_t < 20:
            return
        self._feines_t = ara
        self.config.desa_feines({k: imp.feina_per_desar() for k, imp in list(self.impressores.items())})

    # ---------- per a la web ----------
    def estat(self):
        d = self.config.d
        inv = self.magatzem.resum()
        return {
            "inventari_bobines": inv,
            "versio": VERSIO, "arrencat": self.arrencat, "ara": time.time(),
            "inventari": "inventari.html",
            "impressores": [imp.per_gestio()
                            for k, imp in sorted(self.impressores.items(),
                                                 key=lambda kv: (not kv[1].actiu, not kv[1].connectada,
                                                                 str(kv[1].cfg.get("nom"))))],
            "configurades": [{"serial": x["serial"], "nom": x["nom"], "ip": x["ip"],
                              "codi": "••••" + x["codi"][-2:] if x.get("codi") else ""}
                             for x in d["impressores"]],
            "amb_contrasenya": bool(d.get("contrasenya")),
            "trobades": sorted([v for v in self.descobridor.llista()
                                if v["serial"] not in {x["serial"] for x in d["impressores"]}],
                               key=lambda v: v["nom"]),
            "registre": self.registre.tot(),
        }


# ---------------------------------------------------------------- web

class Servidor(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def fabrica(pont):
    config = pont.config

    class Gestor(http.server.BaseHTTPRequestHandler):
        server_version = "zenkai-pont/" + VERSIO

        def log_message(self, *a):
            pass

        # ---------- respostes ----------
        def _json(self, codi, obj, galeta=None):
            cos = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(codi)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            if galeta is not None:
                self.send_header("Set-Cookie", galeta)
            self.send_header("Content-Length", str(len(cos)))
            self.end_headers()
            self.wfile.write(cos)

        def _cos(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 100000:
                raise ValueError("massa gran")
            dades = self.rfile.read(n) if n else b"{}"
            return json.loads(dades.decode("utf-8") or "{}")

        # ---------- sessió ----------
        def _testimoni(self):
            return hmac.new(config.d["secret"].encode(), (config.d.get("contrasenya") or "").encode(),
                            hashlib.sha256).hexdigest()

        def _dins(self):
            if not config.d.get("contrasenya"):
                return True
            galetes = self.headers.get("Cookie") or ""
            m = re.search(r"(?:^|;\s*)zp=([0-9a-f]+)", galetes)
            return bool(m) and hmac.compare_digest(m.group(1), self._testimoni())

        def _galeta(self, buida=False):
            valor = "" if buida else self._testimoni()
            edat = 0 if buida else 30 * 86400
            return "zp=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Strict" % (valor, edat)

        # ---------- fitxers de la web ----------
        def _envia_cos(self, codi, cos, tipus, extra=None):
            self.send_response(codi)
            self.send_header("Content-Type", tipus)
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(cos)))
            self.end_headers()
            self.wfile.write(cos)

        def _redirigeix(self, on):
            self.send_response(302)
            self.send_header("Location", on)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _estatic(self, nom):
            cami = fitxer_web(nom)
            if not cami:
                return self._json(404, {"error": "no hi és"})
            with open(cami, "rb") as f:
                cos = f.read()
            if nom == "zenkai-nav.js":
                cos = nav_local(cos)
            self._envia_cos(200, cos, TIPUS.get(os.path.splitext(nom)[1], "application/octet-stream"))

        # ---------- rutes ----------
        def do_GET(self):
            ruta = urllib.parse.urlsplit(self.path).path
            if ruta == "/":
                return self._redirigeix("/inventari.html")
            if ruta in ("/pont", "/pont/"):
                return self._estatic("gestio.html")
            if ruta == "/inventari.html":
                if not self._dins():
                    return self._redirigeix("/pont?torna=/inventari.html")
                return self._estatic("inventari.html")
            if ruta == "/zenkai.js":
                return self._estatic("zenkai-local.js")
            if ruta in ("/zenkai.css", "/zenkai-nav.js", "/icona.png"):
                return self._estatic(ruta[1:])
            if ruta == "/api/estat":
                if not self._dins():
                    return self._json(401, {"entra": True})
                return self._json(200, pont.estat())
            if ruta.startswith("/api/fitxer/"):
                if not self._dins():
                    return self._json(401, {"entra": True})
                nom = urllib.parse.unquote(ruta[len("/api/fitxer/"):])
                if nom not in (NOM_INVENTARI, NOM_IMPRESSORES):
                    return self._json(404, {"error": "no hi és"})
                return self._json(200, pont.magatzem.llegeix(nom))
            self._json(404, {"error": "no hi és"})

        def do_PUT(self):
            ruta = urllib.parse.urlsplit(self.path).path
            if not self._dins():
                return self._json(401, {"entra": True})
            if ruta != "/api/fitxer/" + NOM_INVENTARI:
                return self._json(404, {"error": "no hi és"})
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 60 * 1024 * 1024:
                return self._json(413, {"error": "massa gran"})
            try:
                d = json.loads(self.rfile.read(n).decode("utf-8"))
            except ValueError:
                return self._json(400, {"error": "no és JSON"})
            if not isinstance(d, dict) or not isinstance(d.get("items", []), list):
                return self._json(400, {"error": "no sembla un inventari"})
            pont.magatzem.desa_de_la_pagina(d)
            pont.desperta.set()
            return self._json(200, {"ok": True})

        def do_POST(self):
            ruta = urllib.parse.urlsplit(self.path).path
            try:
                dades = self._cos()
            except ValueError:
                return self._json(400, {"error": "no és JSON"})
            if ruta == "/api/entra":
                if contrasenya_bona(str(dades.get("contrasenya") or ""), config.d.get("contrasenya") or ""):
                    return self._json(200, {"ok": True}, galeta=self._galeta())
                time.sleep(1)
                return self._json(403, {"error": "Contrasenya incorrecta"})
            if not self._dins():
                return self._json(401, {"entra": True})
            try:
                if ruta == "/api/surt":
                    return self._json(200, {"ok": True}, galeta=self._galeta(buida=True))
                if ruta == "/api/impressora":
                    pont.desa_impressora(dades)
                    return self._json(200, {"ok": True})
                if ruta == "/api/impressora/esborra":
                    pont.esborra_impressora(str(dades.get("serial") or ""))
                    return self._json(200, {"ok": True})
                if ruta == "/api/impressora/reconnecta":
                    pont.reconnecta(str(dades.get("serial") or ""))
                    return self._json(200, {"ok": True})
                if ruta == "/api/carrega":
                    ok, error = pont.carrega(str(dades.get("serial") or ""), str(dades.get("ranura") or ""),
                                             str(dades.get("bobina") or "") or None)
                    return self._json(200 if ok else 400, {"ok": ok, "error": error})
                if ruta == "/api/contrasenya":
                    nova = str(dades.get("nova") or "")
                    config.d["contrasenya"] = hash_contrasenya(nova) if nova else ""
                    config.desa()
                    pont.registre("Contrasenya de la web " + ("canviada" if nova else "treta"))
                    return self._json(200, {"ok": True}, galeta=self._galeta(buida=not nova))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            self._json(404, {"error": "no hi és"})

    return Gestor


def main():
    ap = argparse.ArgumentParser(description="Zenkai3D · el pont de les impressores")
    ap.add_argument("--dades", default=os.environ.get("ZP_DADES", os.path.join(AQUI, "dades")))
    ap.add_argument("--port", type=int, default=int(os.environ.get("ZP_PORT", "8080")))
    ap.add_argument("--host", default=os.environ.get("ZP_HOST", "0.0.0.0"))
    ap.add_argument("--port-mqtt", type=int, default=8883, help=argparse.SUPPRESS)
    ap.add_argument("--port-ftp", type=int, default=990, help=argparse.SUPPRESS)
    a = ap.parse_args()

    registre = Registre()
    config = Config(a.dades)
    pont = Pont(config, registre, port_mqtt=a.port_mqtt, port_ftp=a.port_ftp, port_web=a.port)
    srv = Servidor((a.host, a.port), fabrica(pont))
    registre("Pont %s en marxa a http://%s:%d (%d impressores)" % (
        VERSIO, a.host, a.port, len(config.d["impressores"])))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
