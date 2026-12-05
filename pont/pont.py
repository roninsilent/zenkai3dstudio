#!/usr/bin/env python3
"""Zenkai3D · el pont de les impressores.

Escolta les impressores Bambu Lab per la xarxa local i, mentre imprimeixen,
envia a l'Apps Script de l'inventari l'estat, el progrés per capes i els grams
de la peça repartits per ranura. L'Apps Script ho escriu al Drive i
l'inventari ho llegeix. Té una web de gestió per afegir-hi impressores i veure
què fan.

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
import urllib.error
import urllib.parse
import urllib.request

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
from bambu import Impressora  # noqa: E402

VERSIO = "1.5"
# segons mínims entre dos enviaments mentre imprimeix (la peça avança a poc a poc)
INTERVAL_MIN = float(os.environ.get("ZP_INTERVAL", "20"))
INTERVAL_INVENTARI = 120     # cada quan miro l'inventari (bobines i ordres)
INVENTARI = "https://roninsilent.github.io/zenkai3dstudio/inventari.html"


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
        self.d = {"impressores": [], "apps_script": "", "contrasenya": "", "secret": ""}
        if os.path.exists(self.cami):
            with open(self.cami, encoding="utf-8") as f:
                self.d.update(json.load(f))
        canvi = False
        if not self.d.get("secret"):
            self.d["secret"] = secrets.token_hex(24)
            canvi = True
        if not self.d.get("clau"):
            # la clau amb què el pont es presenta a l'Apps Script: no cal que
            # l'escrigui ningú, l'script es queda la primera que li arriba
            self.d["clau"] = secrets.token_urlsafe(24)
            canvi = True
        if canvi:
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


def amaga_url(url):
    if not url:
        return ""
    p = urllib.parse.urlsplit(url)
    cami = p.path
    if len(cami) > 28:
        cami = cami[:18] + "…" + cami[-8:]
    return "%s://%s%s" % (p.scheme, p.netloc, cami)


def amb_clau(url, clau):
    """L'adreça de l'Apps Script amb la clau del pont, si no en porta cap."""
    if not url or "clau=" in url:
        return url
    return url + ("&" if "?" in url else "?") + "clau=" + urllib.parse.quote(clau)


# ---------------------------------------------------------------- impressores a la xarxa

MODELS = {"BL-P001": "X1 Carbon", "BL-P002": "X1", "C13": "X1E", "C11": "P1P", "C12": "P1S",
          "N1": "A1 mini", "N2S": "A1", "O1D": "H2D", "O1S": "H2S", "N7": "P2S", "N6": "X2D"}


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
        self.cami_inventari = os.path.join(config.carpeta, "inventari.json")
        self.inventari = None       # la llista de bobines, tal com la torna l'Apps Script
        self.inventari_t = 0.0
        self.vol_inventari = False
        try:
            with open(self.cami_inventari, encoding="utf-8") as f:
                d = json.load(f)
            self.inventari, self.inventari_t = d.get("inventari"), float(d.get("t") or 0)
        except (OSError, ValueError):
            pass
        self.port_mqtt = port_mqtt
        self.port_ftp = port_ftp
        self.impressores = {}
        self.lock = threading.Lock()
        self.desperta = threading.Event()
        self.enviat = {}          # id -> {"t", "estat", "progres", "pesos"}
        self.envia = {"ok": None, "error": None, "intent": None, "ok_t": None}
        self.arrencat = time.time()
        self.batec = time.time()
        self._forca_envia = False
        self._feines_t = 0
        self.descobridor = Descobridor(registre)
        self.descobridor.start()
        feines = config.feines()
        for cfg in config.d["impressores"]:
            self._engega(cfg, feines.get(cfg["serial"]))
        threading.Thread(target=self._bucle_enviament, daemon=True).start()
        threading.Thread(target=self._vigila, daemon=True).start()

    def _vigila(self):
        """Si el bucle que parla amb l'inventari es queda encallat, plego: el
        Docker (o el servei) em torna a engegar net."""
        while True:
            time.sleep(60)
            if time.time() - self.batec > 600:
                self.registre("Fa deu minuts que no avanço: em reinicio", "error")
                time.sleep(1)
                os._exit(4)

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

    # ---------- enviament a l'inventari ----------
    def _cal_enviar(self, snap, ara):
        ant = self.enviat.get(snap["id"])
        if not ant:
            return True
        if snap["estat"] != ant["estat"] or snap["pesos"] != ant["pesos"]:
            return True
        if snap["estat"] in ("running", "pause"):
            if abs(snap["progres"] - ant["progres"]) >= 1 and ara - ant["t"] >= INTERVAL_MIN:
                return True
            return ara - ant["t"] >= 300
        return ara - ant["t"] >= 1800      # per dir que encara hi és

    def _bucle_enviament(self):
        espera_error = 0
        while True:
            self.desperta.wait(5)
            self.desperta.clear()
            ara = time.time()
            self.batec = ara
            self._desa_feines(ara)
            self._segueix_ips()
            if espera_error and ara < espera_error:
                continue
            url = self.config.d.get("apps_script")
            if not url:
                continue
            if self.vol_inventari or ara - self.inventari_t > INTERVAL_INVENTARI:
                self.vol_inventari = False
                ok, error, _ = self._crida(url, {"accio": "inventari"})
                if not ok:
                    self.inventari_t = ara - INTERVAL_INVENTARI + 60   # ho torno a provar d'aquí a un minut
            snaps = [imp.per_inventari() for imp in list(self.impressores.values())]
            pendents = [s for s in snaps if self._cal_enviar(s, ara)]
            if self._forca_envia:
                self._forca_envia, pendents = False, snaps
            elif not pendents:
                continue
            ok, error = self._envia(url, pendents)
            if ok:
                espera_error = 0
                for s in pendents:
                    self.enviat[s["id"]] = dict(s, t=ara)
            else:
                espera_error = time.time() + 30
                self.registre("No he pogut enviar a l'inventari: %s" % error, "error")

    def envia_ara(self):
        url = self.config.d.get("apps_script")
        if not url:
            return False, "Encara no hi ha l'adreça de l'Apps Script."
        snaps = [imp.per_inventari() for imp in list(self.impressores.values())]
        ok, error = self._envia(url, snaps)
        if ok:
            ara = time.time()
            for s in snaps:
                self.enviat[s["id"]] = dict(s, t=ara)
            self.registre("Enviat a l'inventari a mà (%d impressores)" % len(snaps))
        return ok, error

    def carrega(self, serial, ranura, uid):
        """Posa una bobina de l'inventari a una ranura (o la treu)."""
        url = self.config.d.get("apps_script")
        if not url:
            return False, "Encara no hi ha l'adreça de l'Apps Script."
        ok, error, _ = self._crida(url, {"accio": "carrega", "impressora": serial,
                                         "ranura": ranura, "bobina": uid or None})
        if ok:
            imp = self.impressores.get(serial)
            nom = imp.cfg.get("nom") if imp else serial
            b = next((x for x in (self.inventari or {}).get("bobines", []) if x.get("uid") == uid), None)
            self.registre("%s · %s: %s" % (nom, ranura, ("%s %s" % (b["nom"], b["material"])) if b else "buida"))
        return ok, error

    def _envia(self, url, impressores):
        ok, error, _ = self._crida(url, {
            "impressores": impressores, "enviat": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "font": "zenkai-pont " + VERSIO,
            "pont": {"web": "http://%s:%d" % (ip_local(), self.port_web), "versio": VERSIO,
                     "arrencat": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.arrencat)),
                     "reinici_t": self.config.d.get("reinici_t"),
                     "reinici_error": self.config.d.get("reinici_error")}})
        return ok, error

    def _mira_ordres(self, ordre):
        """L'inventari em pot demanar que em reiniciï. La contrasenya hi arriba
        resumida (SHA-256); la primera que arriba és la que queda com a bona."""
        r = ordre.get("reinici") if isinstance(ordre, dict) else None
        if not isinstance(r, dict):
            return
        try:
            t = float(r.get("t") or 0)
        except (TypeError, ValueError):
            return
        h = str(r.get("h") or "").lower()
        d = self.config.d
        if t <= float(d.get("reinici_t") or 0) or not re.fullmatch(r"[0-9a-f]{64}", h):
            return
        d["reinici_t"] = t
        bona = d.get("reinici_hash") or ""
        if bona and not hmac.compare_digest(bona, h):
            d["reinici_error"] = t
            self.config.desa()
            self.registre("M'han demanat que em reiniciï des de l'inventari, però la contrasenya no és bona", "error")
            self._forca_envia = True
            self.desperta.set()
            return
        if not bona:
            d["reinici_hash"] = h
        d.pop("reinici_error", None)
        self.config.desa()
        self.registre("Em reinicio: m'ho han demanat des de l'inventari")
        threading.Timer(2.0, lambda: os._exit(3)).start()

    def _desa_inventari(self, inv):
        self._mira_ordres(inv.get("ordre"))
        self.inventari, self.inventari_t = inv, time.time()
        try:
            tmp = self.cami_inventari + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"inventari": inv, "t": self.inventari_t}, f, ensure_ascii=False)
            os.replace(tmp, self.cami_inventari)
        except OSError:
            pass

    def _crida(self, url, obj):
        """POST a l'Apps Script. Torna (ok, error, resposta)."""
        cos = json.dumps(obj).encode("utf-8")
        self.envia["intent"] = time.time()
        resp = {}
        try:
            req = urllib.request.Request(amb_clau(url, self.config.d.get("clau", "")), data=cos, method="POST",
                                         headers={"Content-Type": "application/json"})
            # L'Apps Script respon amb una redirecció cap a la resposta: urllib la segueix
            with urllib.request.urlopen(req, timeout=40) as r:
                txt = r.read().decode("utf-8", "replace")
            try:
                resp = json.loads(txt)
            except ValueError:
                resp = {"ok": False, "error": "resposta estranya: " + txt[:120]}
            if isinstance(resp.get("inventari"), dict):
                self._desa_inventari(resp["inventari"])
            if resp.get("ok"):
                self.envia.update(ok=True, error=None, ok_t=time.time())
                return True, None, resp
            error = resp.get("error") or "l'Apps Script diu que no"
        except urllib.error.HTTPError as e:
            error = "HTTP %s" % e.code
        except (urllib.error.URLError, OSError) as e:
            error = str(getattr(e, "reason", e))
        self.envia.update(ok=False, error=error)
        return False, error, resp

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
        if d.get("apps_script") and time.time() - self.inventari_t > 60:
            self.vol_inventari = True      # algú mira la web: que la llista de bobines sigui fresca
            self.desperta.set()
        return {
            "inventari_bobines": self.inventari,
            "inventari_t": self.inventari_t or None,
            "versio": VERSIO, "arrencat": self.arrencat, "ara": time.time(),
            "inventari": INVENTARI,
            "apps_script": amaga_url(d.get("apps_script")),
            "enviament": self.envia,
            "impressores": [dict(imp.per_gestio(), enviat=(self.enviat.get(k) or {}).get("t"))
                            for k, imp in sorted(self.impressores.items(),
                                                 key=lambda kv: (not kv[1].actiu, not kv[1].connectada,
                                                                 str(kv[1].cfg.get("nom"))))],
            "configurades": [{"serial": x["serial"], "nom": x["nom"], "ip": x["ip"],
                              "codi": "••••" + x["codi"][-2:] if x.get("codi") else ""}
                             for x in d["impressores"]],
            "amb_contrasenya": bool(d.get("contrasenya")),
            "reinici_amb_contrasenya": bool(d.get("reinici_hash")),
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

        # ---------- rutes ----------
        def do_GET(self):
            ruta = urllib.parse.urlsplit(self.path).path
            if ruta in ("/", "/index.html"):
                with open(os.path.join(AQUI, "gestio.html"), "rb") as f:
                    cos = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(cos)))
                self.end_headers()
                self.wfile.write(cos)
                return
            if ruta == "/api/estat":
                if not self._dins():
                    return self._json(401, {"entra": True})
                return self._json(200, pont.estat())
            self._json(404, {"error": "no hi és"})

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
                if ruta == "/api/apps-script":
                    url = str(dades.get("url") or "").strip()
                    if url and not re.match(r"^https://script\.google(usercontent)?\.com/", url):
                        raise ValueError("Ha de ser l'adreça de l'Apps Script (https://script.google.com/…).")
                    config.d["apps_script"] = url
                    config.desa()
                    pont.enviat.clear()
                    pont.desperta.set()
                    pont.registre("Adreça de l'Apps Script canviada")
                    return self._json(200, {"ok": True})
                if ruta == "/api/carrega":
                    ok, error = pont.carrega(str(dades.get("serial") or ""), str(dades.get("ranura") or ""),
                                             str(dades.get("bobina") or "") or None)
                    return self._json(200 if ok else 502, {"ok": ok, "error": error})
                if ruta == "/api/envia-ara":
                    ok, error = pont.envia_ara()
                    return self._json(200 if ok else 502, {"ok": ok, "error": error})
                if ruta == "/api/reinici/oblida":
                    config.d.pop("reinici_hash", None)
                    config.desa()
                    pont.registre("Contrasenya de reinici oblidada: la pròxima que arribi de l'inventari serà la bona")
                    return self._json(200, {"ok": True})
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
