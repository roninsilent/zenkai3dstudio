"""Una impressora Bambu Lab a la xarxa local.

L'estat en directe arriba per MQTT (port 8883, usuari «bblp» i el codi
d'accés de la pantalla). Els grams de la peça no hi són: surten del fitxer
3MF que la impressora té guardat, que es baixa per FTPS (port 990) i es llegeix
de Metadata/slice_info.config. Quina ranura de l'AMS fa servir cada filament
ho diu «ams_mapping», que la impressora envia quan comença la impressió.
"""

import copy
import ftplib
import io
import json
import re
import ssl
import threading
import time
import zipfile
import xml.etree.ElementTree as ET

from mqtt_mini import ClientMQTT, ErrorMQTT

ACTIUS = {"PREPARE", "RUNNING", "PAUSE", "SLICING", "INIT"}
PUSHALL = json.dumps({"pushing": {"sequence_id": "0", "command": "pushall",
                                  "version": 1, "push_target": 1}})


def _context_tls():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE   # certificat propi de la impressora
    # la impressora tanca el canal de dades sense l'adéu de TLS
    ctx.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
    # la P2S no contesta mai una salutació TLS 1.3 i la connexió es queda penjada
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    return ctx


# ---------------------------------------------------------------- FTPS

class FTPSImplicit(ftplib.FTP_TLS):
    """FTPS implícit: xifrat des del primer byte. La impressora vol que el
    canal de dades reutilitzi la sessió TLS del canal de control."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._sock = None

    @property
    def sock(self):
        return self._sock

    @sock.setter
    def sock(self, valor):
        if valor is not None and not isinstance(valor, ssl.SSLSocket):
            valor = self.context.wrap_socket(valor, server_hostname=self.host)
        self._sock = valor

    def ntransfercmd(self, cmd, rest=None):
        conn, mida = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, server_hostname=self.host,
                                            session=self.sock.session)
        return conn, mida

    def _llegeix_dades(self, cmd, escriu, bloc=65536):
        conn = self.transfercmd(cmd)
        try:
            while True:
                try:
                    tros = conn.recv(bloc)
                except (ssl.SSLEOFError, ssl.SSLZeroReturnError):
                    break
                if not tros:
                    break
                escriu(tros)
        finally:
            conn.close()
        return self.voidresp()

    def llista(self, cami):
        """Noms dels fitxers d'una carpeta (LIST, a l'estil Unix)."""
        self.voidcmd("TYPE A")
        buf = io.BytesIO()
        self._llegeix_dades("LIST " + cami, buf.write)
        noms = []
        for linia in buf.getvalue().decode("utf-8", "replace").splitlines():
            parts = linia.split(None, 8)
            if len(parts) == 9 and not linia.startswith("d"):
                noms.append(parts[8])
        return noms

    def baixa(self, cami, escriu, bloc=65536):
        """RETR sense el tancament net de TLS que fa ftplib: la impressora
        no el contesta i ftplib s'hi queda encallat o peta."""
        self.voidcmd("TYPE I")
        return self._llegeix_dades("RETR " + cami, escriu, bloc)


def candidats(subtask_name, gcode_file):
    """On pot ser el 3MF de la impressió: el nom de la feina amb .3mf o
    .gcode.3mf, a /cache/ o a l'arrel. Com ho busca la integració del HA."""
    noms = []

    def afegeix(base):
        base = (base or "").strip()
        if not base:
            return
        if base.lower().endswith(".3mf"):
            noms.append(base)
        else:
            noms.append(base + ".3mf")
            noms.append(base + ".gcode.3mf")

    afegeix(subtask_name)
    g = (gcode_file or "").strip()
    # «Metadata/plate_1.gcode» és el gcode de dins del 3MF, no un fitxer de la targeta
    if g and g != subtask_name and "metadata/" not in g.lower():
        afegeix(g)
    out = []
    for n in noms:
        if n.startswith("/"):
            out.append(n)
        nom = n.split("/")[-1]
        for d in ("/cache/", "/"):
            out.append(d + nom)
    vistos, unics = set(), []
    for c in out:
        if c not in vistos:
            vistos.add(c)
            unics.append(c)
    return unics


def _net(t):
    return re.sub(r"[^a-z0-9]", "", (t or "").lower())


def baixa_3mf(ip, codi, camins, port=990, timeout=30, nom_feina=None):
    """Torna (camí, bytes, vistos): el primer 3MF que existeixi. Si cap dels
    camins previstos hi és, el busca per nom a les carpetes on la impressora
    sol desar-los. «vistos» són els 3MF que ha trobat, per si no n'hi ha cap
    que lligui."""
    ftp = FTPSImplicit(context=_context_tls(), timeout=timeout)
    ftp.connect(ip, port)
    try:
        ftp.login("bblp", codi)
        ftp.prot_p()

        def prova(cami):
            buf = io.BytesIO()
            try:
                ftp.baixa(cami, buf.write)
            except ftplib.error_perm:
                return None
            return buf.getvalue() or None

        for cami in camins:
            dades = prova(cami)
            if dades:
                return cami, dades, []
        vistos, objectiu = [], _net(nom_feina)
        for carpeta in ("/cache", "/", "/sdcard", "/model", "/data/Metadata"):
            try:
                noms = ftp.llista(carpeta)
            except (ftplib.Error, OSError):
                continue
            for nom in noms:
                if not nom.lower().endswith(".3mf"):
                    continue
                vistos.append(carpeta.rstrip("/") + "/" + nom)
                arrel = _net(re.sub(r"(\.gcode)?\.3mf$", "", nom, flags=re.I))
                if objectiu and arrel and (arrel.startswith(objectiu) or objectiu.startswith(arrel)):
                    cami = carpeta.rstrip("/") + "/" + nom
                    dades = prova(cami)
                    if dades:
                        return cami, dades, vistos
        return None, None, vistos
    finally:
        try:
            ftp.quit()
        except Exception:
            ftp.close()


# ---------------------------------------------------------------- 3MF

def llegeix_slice_info(dades_3mf, placa=None):
    """[{id, g, tipus, color}] de la placa que toca (o la primera)."""
    with zipfile.ZipFile(io.BytesIO(dades_3mf)) as z:
        arrel = ET.fromstring(z.read("Metadata/slice_info.config"))
    plaques = arrel.findall("plate")
    if not plaques:
        return []
    triada = plaques[0]
    if placa is not None:
        for p in plaques:
            for m in p.findall("metadata"):
                if m.get("key") == "index" and str(m.get("value")) == str(placa):
                    triada = p
    out = []
    for f in triada.findall("filament"):
        try:
            fid = int(f.get("id"))
            g = float(f.get("used_g") or 0)
        except (TypeError, ValueError):
            continue
        if g > 0:
            out.append({"id": fid, "g": g, "tipus": f.get("type") or "",
                        "color": (f.get("color") or "").upper()})
    return out


def placa_de(gcode_file):
    m = re.search(r"plate_(\d+)\.gcode", gcode_file or "")
    return int(m.group(1)) if m else None


def nom_ranura(v):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    if 0 <= v < 16:
        return "AMS %d Tray %d" % (v // 4 + 1, v % 4 + 1)
    if 128 <= v <= 135:
        return "AMS HT %d" % (v - 127)
    if v in (254, 255):   # bobina externa (255 quan no hi ha AMS)
        return "External Spool"
    return None


def _index(uid, tid):
    """Número de ranura global: AMS normals 0-15, AMS HT 128-135."""
    uid, tid = int(uid), int(tid)
    return uid if uid >= 128 else uid * 4 + tid


def _safates(print_):
    """{ranura: {tipus, color}} del que diu l'AMS."""
    out = {}
    ams = (print_.get("ams") or {}).get("ams") or []
    for u in ams:
        try:
            uid = int(u.get("id"))
        except (TypeError, ValueError):
            continue
        for t in u.get("tray") or []:
            try:
                tid = int(t.get("id"))
            except (TypeError, ValueError):
                continue
            k = nom_ranura(_index(uid, tid))
            if k:
                out[k] = {"tipus": t.get("tray_type") or "", "color": (t.get("tray_color") or "")[:6].upper()}
    vt = print_.get("vt_tray") or {}
    if vt:
        out["External Spool"] = {"tipus": vt.get("tray_type") or "", "color": (vt.get("tray_color") or "")[:6].upper()}
    return out


def ranures_reals(print_):
    """Les ranures que té de debò: les de cada AMS connectat i la bobina
    externa (totes en tenen; les de dos broquets, dues)."""
    out = []
    for u in ((print_.get("ams") or {}).get("ams") or []):
        for t in u.get("tray") or []:
            try:
                k = nom_ranura(_index(u.get("id"), t.get("id")))
            except (TypeError, ValueError):
                continue
            if k and k not in out:
                out.append(k)
    vir = print_.get("vir_slot")
    out.append("External Spool")
    if isinstance(vir, list) and len(vir) > 1:
        out.append("External Spool 2")
    return out


def reparteix(filaments, mapping, print_):
    """{ranura: grams de la peça sencera}."""
    pesos = {}
    safates = _safates(print_)
    ams = (print_.get("ams") or {})
    te_ams = bool(ams.get("ams")) and str(ams.get("ams_exist_bits", "1")) != "0"
    for f in filaments:
        k = None
        i = f["id"] - 1
        if mapping and 0 <= i < len(mapping):
            k = nom_ranura(mapping[i])
        if k is None and len(filaments) == 1:
            ara = ams.get("tray_now")
            k = nom_ranura(ara) if ara not in (None, "", "255") else None
            if k is None and not te_ams:
                k = "External Spool"
        if k is None:
            iguals = [r for r, s in safates.items()
                      if s["color"] == f["color"].lstrip("#")[:6] and s["tipus"] == f["tipus"]]
            if len(iguals) == 1:
                k = iguals[0]
        if k is None:
            k = "Filament %d" % f["id"]
        pesos[k] = round(pesos.get(k, 0) + f["g"], 2)
    return pesos


def fusiona(base, nou):
    """Les P1 i A1 només envien el que ha canviat: s'ha d'anar sumant."""
    for k, v in nou.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            fusiona(base[k], v)
        else:
            base[k] = copy.deepcopy(v)


# ---------------------------------------------------------------- la impressora

class Impressora(threading.Thread):
    def __init__(self, cfg, registre, quan_canvia, feina_desada=None, port_mqtt=8883, port_ftp=990):
        super().__init__(daemon=True)
        self.cfg = dict(cfg)
        self.registre = registre
        self.quan_canvia = quan_canvia
        self.port_mqtt = port_mqtt
        self.port_ftp = port_ftp
        self.lock = threading.Lock()
        self.estat = {}
        self.connectada = False
        self.error = None
        self.darrer_missatge = 0.0
        self.actiu = False
        self.feina = feina_desada or {}
        if self.feina.get("error"):
            self.feina["error"] = None      # després de reiniciar, ho torna a provar
        self._mapping = None
        self._mapping_t = 0.0
        self._baixant = False
        self._atura = threading.Event()
        self._client = None

    # ---------- cicle de vida ----------
    def atura(self):
        self._atura.set()
        c = self._client
        if c:
            try:
                c.tanca()
            except Exception:
                pass

    def run(self):
        espera = 2
        nom = self.cfg.get("nom") or self.cfg.get("serial")
        while not self._atura.is_set():
            c = ClientMQTT(self.cfg["ip"], self.port_mqtt, "bblp", self.cfg["codi"])
            self._client = c
            try:
                c.connecta()
                serial = self.cfg["serial"]
                c.subscriu("device/%s/report" % serial)
                c.publica("device/%s/request" % serial, PUSHALL)
                darrer_pushall = time.time()
                with self.lock:
                    self.connectada, self.error = True, None
                self.registre("%s: connectada" % nom)
                self.quan_canvia(self)
                espera = 2
                while not self._atura.is_set():
                    m = c.espera_missatge(1.0)
                    if m:
                        self._processa(m[1])
                    if time.time() - darrer_pushall > 600:
                        c.publica("device/%s/request" % serial, PUSHALL)
                        darrer_pushall = time.time()
            except (ErrorMQTT, OSError, ssl.SSLError, ValueError) as e:
                if not self._atura.is_set():
                    with self.lock:
                        primer = self.connectada or self.error != str(e)
                        self.connectada, self.error = False, str(e)
                    if primer:
                        self.registre("%s: %s" % (nom, e), "error")
                    self.quan_canvia(self)
            finally:
                try:
                    c.tanca()
                except Exception:
                    pass
            self._atura.wait(espera)
            espera = min(espera * 2, 60)

    # ---------- missatges ----------
    def _processa(self, cru):
        try:
            d = json.loads(cru.decode("utf-8", "replace"))
        except ValueError:
            return
        p = d.get("print") if isinstance(d, dict) else None
        if not isinstance(p, dict):
            return
        nova = False
        with self.lock:
            self.darrer_missatge = time.time()
            if "print" not in self.estat:
                self.estat["print"] = {}
            fusiona(self.estat["print"], p)
            pr = self.estat["print"]
            if isinstance(p.get("ams_mapping"), list) and p["ams_mapping"]:
                self._mapping = list(p["ams_mapping"])
                self._mapping_t = time.time()
            estat = str(pr.get("gcode_state") or "").upper()
            actiu = estat in ACTIUS
            clau = "|".join(str(pr.get(k) or "") for k in ("task_id", "subtask_id", "subtask_name", "gcode_file"))
            if actiu and (not self.actiu or clau != self.feina.get("clau")):
                if not (self.feina.get("clau") == clau and self.feina.get("viva")):
                    nova = True
                    self.feina = {"clau": clau, "viva": True, "inici": time.time(),
                                  "fitxer": None, "filaments": [], "pesos": {}, "error": None,
                                  "subtask": pr.get("subtask_name") or "", "gcode": pr.get("gcode_file") or ""}
            if not actiu and self.feina.get("viva") and estat in ("FINISH", "FAILED", "IDLE"):
                self.feina["viva"] = False
            self.actiu = actiu
            # el mapatge arriba amb l'ordre d'imprimir, just abans o just després;
            # un de més vell és d'una altra peça
            if self.feina.get("viva") and self._mapping and self._mapping_t >= self.feina.get("inici", 0) - 90:
                if self.feina.get("mapping") != self._mapping:
                    self.feina["mapping"] = list(self._mapping)
                    if self.feina.get("filaments"):
                        self.feina["pesos"] = reparteix(self.feina["filaments"], self.feina["mapping"], pr)
        if nova:
            self.registre("%s: comença «%s»" % (self.cfg.get("nom"), self.feina.get("subtask") or "?"))
        # una feina nova, o una que ve d'abans de reiniciar el pont i encara no té els grams
        if (self.feina.get("viva") and not self.feina.get("filaments") and not self.feina.get("error")
                and not self._baixant):
            self._baixant = True
            threading.Thread(target=self._baixa_feina, args=(self.feina["clau"],), daemon=True).start()
        self.quan_canvia(self)

    def _baixa_feina(self, clau):
        try:
            self._baixa_feina_ara(clau)
        finally:
            self._baixant = False

    def _baixa_feina_ara(self, clau):
        nom = self.cfg.get("nom")
        if (self.estat.get("print") or {}).get("sdcard") is False:
            # sense targeta, la peça és a la memòria interna i per FTP no s'hi arriba
            with self.lock:
                if self.feina.get("clau") == clau:
                    self.feina["error"] = "no té targeta de memòria i sense targeta no puc llegir el fitxer de la peça"
            self.registre("%s: no té targeta de memòria i sense targeta no puc llegir el fitxer de la peça" % nom, "error")
            self.quan_canvia(self)
            return
        camins = candidats(self.feina.get("subtask"), self.feina.get("gcode"))
        darrer_error = None
        for intent in range(12):
            if self._atura.is_set() or self.feina.get("clau") != clau:
                return
            try:
                cami, dades, vistos = baixa_3mf(self.cfg["ip"], self.cfg["codi"], camins, port=self.port_ftp,
                                                nom_feina=self.feina.get("subtask"))
                if dades:
                    filaments = llegeix_slice_info(dades, placa_de(self.feina.get("gcode")))
                    with self.lock:
                        if self.feina.get("clau") != clau:
                            return
                        self.feina["fitxer"] = cami
                        self.feina["filaments"] = filaments
                        self.feina["pesos"] = reparteix(filaments, self.feina.get("mapping"),
                                                        self.estat.get("print", {}))
                        self.feina["error"] = None
                    total = sum(f["g"] for f in filaments)
                    self.registre("%s: la peça fa %.1f g (%s)" % (nom, total, cami.split("/")[-1]))
                    self.quan_canvia(self)
                    return
                darrer_error = "no he trobat el fitxer de la peça a la impressora" + (
                    " (hi ha: %s)" % ", ".join(v.split("/")[-1] for v in vistos[:5]) if vistos else " (no hi ha cap 3MF)")
            except (OSError, ftplib.Error, zipfile.BadZipFile, KeyError, ET.ParseError, EOFError) as e:
                darrer_error = "no he pogut llegir el fitxer de la peça: %s" % e
            self._atura.wait(10)
        with self.lock:
            if self.feina.get("clau") == clau:
                self.feina["error"] = darrer_error
        self.registre("%s: %s" % (nom, darrer_error), "error")
        self.quan_canvia(self)

    # ---------- el que se n'explica ----------
    def progres(self):
        p = self.estat.get("print", {})
        estat = str(p.get("gcode_state") or "").upper()
        if estat == "FINISH":
            return 100.0
        if estat in ("PREPARE", "SLICING", "INIT"):
            return 0.0
        try:
            capa, capes = int(p.get("layer_num") or 0), int(p.get("total_layer_num") or 0)
        except (TypeError, ValueError):
            capa, capes = 0, 0
        if capes > 0:
            return round(max(0.0, min(100.0, 100.0 * capa / capes)), 1)
        try:
            return float(p.get("mc_percent") or 0)
        except (TypeError, ValueError):
            return 0.0

    def per_inventari(self):
        """El que s'envia a l'Apps Script."""
        with self.lock:
            p = self.estat.get("print", {})
            estat = str(p.get("gcode_state") or "unknown").lower() if self.connectada else "offline"
            pesos = dict(self.feina.get("pesos") or {}) if self.feina.get("clau") else {}
            return {"id": self.cfg["serial"], "nom": self.cfg.get("nom") or self.cfg["serial"],
                    "estat": estat, "progres": self.progres(),
                    "pes": round(sum(pesos.values()), 2), "pesos": pesos,
                    "ranures": ranures_reals(p) if (self.connectada and p) else []}

    def per_gestio(self):
        with self.lock:
            p = self.estat.get("print", {})
            ams = []
            for u in (p.get("ams") or {}).get("ams") or []:
                for t in u.get("tray") or []:
                    try:
                        idx = _index(u.get("id"), t.get("id"))
                    except (TypeError, ValueError):
                        continue
                    ams.append({"ranura": nom_ranura(idx), "tipus": t.get("tray_type") or "",
                                "color": (t.get("tray_color") or "")[:6], "resta": t.get("remain")})
            vt = p.get("vt_tray") or {}
            if vt.get("tray_type"):
                ams.append({"ranura": "External Spool", "tipus": vt.get("tray_type") or "",
                            "color": (vt.get("tray_color") or "")[:6], "resta": None})
            f = self.feina
            return {
                "id": self.cfg["serial"], "nom": self.cfg.get("nom"), "ip": self.cfg.get("ip"),
                "connectada": self.connectada, "error": self.error,
                "darrer_missatge": self.darrer_missatge or None,
                "estat": str(p.get("gcode_state") or "").lower() or None,
                "progres": self.progres(), "capa": p.get("layer_num"), "capes": p.get("total_layer_num"),
                "percent": p.get("mc_percent"), "queda_min": p.get("mc_remaining_time"),
                "tasca": p.get("subtask_name") or None,
                "broquet": p.get("nozzle_temper"), "llit": p.get("bed_temper"),
                "ams": ams,
                "feina": {"viva": bool(f.get("viva")), "fitxer": f.get("fitxer"), "error": f.get("error"),
                          "pesos": f.get("pesos") or {}, "mapping": f.get("mapping")} if f.get("clau") else None,
            }

    def feina_per_desar(self):
        with self.lock:
            return copy.deepcopy(self.feina)
