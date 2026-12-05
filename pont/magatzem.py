"""El magatzem del pont: l'inventari i el que passa a les impressores, en
fitxers d'aquesta mateixa màquina.

Dos fitxers, amb els mateixos noms i formats que tenien al Drive, perquè la
pàgina de l'inventari els llegeixi igual:

  zenkai3d-inventari.json    les bobines, què hi ha a cada ranura
                             (carregades, amb l'hora de cada canvi a
                             carregadesT) i quins consums ja s'han descomptat
                             (consum.aplicats)
  zenkai3d-impressores.json  l'estat de cada impressora i els consums de les
                             impressions (els grams de cada ranura)

Quan una impressió acaba, el pont descompta els grams de la bobina ell
mateix i ho apunta a consum.aplicats; si la pàgina ho fa abans, ho troba
apuntat i no ho torna a fer.
"""

import datetime
import json
import math
import os
import shutil
import threading
import time

NOM_INVENTARI = "zenkai3d-inventari.json"
NOM_IMPRESSORES = "zenkai3d-impressores.json"
ACTIUS = ("running", "pause")                 # hi passa filament
COMENCANT = ("prepare", "slicing", "init")    # encara no, però és una impressió nova
DIES_HISTORIAL = 120
COPIES = 30


def iso(t):
    d = datetime.datetime.fromtimestamp(t, datetime.timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % int((t % 1) * 1000)


def num(v):
    try:
        n = float(str(v).replace(",", ".")) if not isinstance(v, (int, float)) else float(v)
    except (TypeError, ValueError):
        return 0.0
    return n if math.isfinite(n) else 0.0


def arrodoneix(x, decimals=1):
    f = 10 ** decimals
    return math.floor(x * f + 0.5) / f


def quantitat(it):
    q = it.get("quantitat")
    if q is None:
        return 1
    try:
        q = float(q)
    except (TypeError, ValueError):
        return 1
    return max(0, int(math.floor(q + 0.5))) if math.isfinite(q) else 1


def nominal(it):
    return num(it.get("pes_net_nominal_g")) or 1000.0


# ---------------------------------------------------------------- consums

def _troba(llista, cid):
    for c in llista:
        if isinstance(c, dict) and c.get("id") == cid:
            return c
    return None


def _bobina_carregada(carregades, impressora, ranura):
    c = (carregades or {}).get(impressora) or {}
    v = c.get(ranura)
    return str(v) if v else None


def _tanca(dades, impressora, impressio, com, pesos_finals, ara_txt, carregades=None):
    if not impressio:
        return
    queden = []
    for c in dades["consums"]:
        if c.get("impressio") != impressio or c.get("final"):
            queden.append(c)
            continue
        if pesos_finals:
            t = num(pesos_finals.get(c.get("ranura")))
            if t > 0:
                c["total"] = t
            c["g"] = arrodoneix(num(c.get("total")))
        if not c.get("bobina") and carregades:
            c["bobina"] = _bobina_carregada(carregades, impressora, c.get("ranura"))
        c["final"] = True
        c["com"] = com
        c["acabat"] = ara_txt
        if num(c.get("g")) >= 0.5:        # una ranura que al final no ha gastat res, fora
            queden.append(c)
    dades["consums"] = queden


def aplica_estat(dades, impressores, carregades, ara):
    """Posa al dia l'estat de les impressores i els consums. És la mateixa
    lògica que feia l'Apps Script, ara aquí."""
    ara_txt = iso(ara)
    dades["versio"] = 1
    if not isinstance(dades.get("impressores"), dict):
        dades["impressores"] = {}
    if not isinstance(dades.get("consums"), list):
        dades["consums"] = []

    for p in impressores:
        if not p or not p.get("id"):
            continue
        pid = str(p["id"])
        ant = dades["impressores"].get(pid) or {}
        estat = str(p.get("estat") or "unknown").lower()
        progres = num(p.get("progres"))
        pesos = {}
        for k, v in (p.get("pesos") or {}).items():
            if num(v) > 0:
                pesos[k] = num(v)
        reg = {
            "id": pid, "nom": str(p.get("nom") or ant.get("nom") or pid),
            "estat": estat, "progres": progres, "pes": num(p.get("pes")), "pesos": pesos,
            "vist": ara_txt, "impressio": ant.get("impressio"),
            "oberta": bool(ant.get("oberta")), "inici": ant.get("inici"),
        }
        actiu = estat in ACTIUS
        comenca = estat in COMENCANT

        # una impressió nova: comença sense que n'hi hagués cap d'oberta, o el
        # progrés torna enrere de cop (n'ha començat una altra sense aturada)
        nova = (actiu or comenca) and (not reg["oberta"] or (
            actiu and ant.get("progres") is not None and progres + 5 < num(ant.get("progres"))))
        if nova:
            if reg["oberta"]:
                _tanca(dades, pid, reg["impressio"], "nova", None, ara_txt)
            reg["impressio"] = pid + "|" + ara_txt
            reg["oberta"] = True
            reg["inici"] = ara_txt

        if reg["oberta"] and actiu:
            for ranura, total in pesos.items():
                cid = reg["impressio"] + "|" + ranura
                c = _troba(dades["consums"], cid)
                if not c:
                    c = {"id": cid, "impressio": reg["impressio"], "impressora": pid, "ranura": ranura,
                         "bobina": None, "g": 0, "total": total, "final": False, "inici": reg["inici"]}
                    dades["consums"].append(c)
                if c.get("final"):
                    continue
                c["nomImpressora"] = reg["nom"]
                c["total"] = total
                c["g"] = arrodoneix(total * max(0.0, min(100.0, progres)) / 100)
                c["actualitzat"] = ara_txt
                if not c.get("bobina"):
                    c["bobina"] = _bobina_carregada(carregades, pid, ranura)

        # s'ha acabat: si ha anat bé, la peça sencera; si no, fins on ha arribat.
        # «offline» i «unknown» no diuen res: no hi toco.
        if reg["oberta"] and estat in ("finish", "failed", "idle"):
            _tanca(dades, pid, reg["impressio"], estat, pesos if estat == "finish" else None,
                   ara_txt, carregades)
            reg["oberta"] = False

        dades["impressores"][pid] = reg

    limit = ara - DIES_HISTORIAL * 86400
    def viu(c):
        if not c.get("final"):
            return True
        try:
            t = datetime.datetime.fromisoformat(
                str(c.get("acabat") or c.get("actualitzat") or c.get("inici")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return True
        return t >= limit
    dades["consums"] = [c for c in dades["consums"] if isinstance(c, dict) and viu(c)]
    dades["actualitzat"] = ara_txt
    return dades


# ---------------------------------------------------------------- inventari

def descompta(it, g):
    """Treu grams de la bobina oberta. Si no n'hi ha prou i en queden de
    precintades, n'obre una; si no en queden, esgotada. Com la pàgina."""
    nom = nominal(it)
    qt = quantitat(it)
    rest = it.get("pes_restant_g")
    rest = num(rest) if rest not in (None, "") else (nom if qt else 0.0)
    rest -= g
    while rest <= 0 and qt > 1:
        qt -= 1
        rest += nom
    if rest < 0:
        rest = 0.0
    if rest <= 0 and qt <= 1:
        qt = 0
    it["quantitat"] = qt
    it["pes_restant_g"] = arrodoneix(rest)
    it["percent_restant"] = int(math.floor(it["pes_restant_g"] / nom * 100 + 0.5))
    if qt == 0:
        it["pes_restant_g"] = 0
        it["percent_restant"] = 0
        it["comprar"] = True


def aplica_consums(inv, imp, ara):
    """Descompta les impressions acabades que encara no s'han descomptat.
    Torna (grams descomptats, si ha canviat res)."""
    consum = inv.get("consum") if isinstance(inv.get("consum"), dict) else {}
    aplicats = consum.get("aplicats") if isinstance(consum.get("aplicats"), dict) else {}
    assignats = consum.get("assignats") if isinstance(consum.get("assignats"), dict) else {}
    items = inv.get("items") if isinstance(inv.get("items"), list) else []
    per_uid = {str(it.get("uid")): it for it in items if isinstance(it, dict) and it.get("uid")}
    total, canvi, hi_son = 0.0, False, set()
    for c in (imp.get("consums") or []):
        if not isinstance(c, dict) or not c.get("id"):
            continue
        hi_son.add(c["id"])
        if not c.get("final") or aplicats.get(c["id"]):
            continue
        uid = assignats.get(c["id"]) or c.get("bobina")
        if not uid:
            continue                       # espera que diguis de quina bobina era
        g = num(c.get("g"))
        it = per_uid.get(str(uid))
        if it is not None and g > 0:
            descompta(it, g)
            total += g
        aplicats[c["id"]] = {"t": int(ara * 1000), "uid": uid, "g": g}
        canvi = True
    vell = (ara - 150 * 86400) * 1000
    for cid in list(aplicats.keys()):
        a = aplicats[cid]
        if cid not in hi_son and not (isinstance(a, dict) and num(a.get("t")) > vell):
            del aplicats[cid]
            assignats.pop(cid, None)
            canvi = True
    if canvi:
        consum["aplicats"], consum["assignats"] = aplicats, assignats
        inv["consum"] = consum
        inv["updatedAt"] = iso(ara)
    return total, canvi


def resum(inv):
    """Les bobines en curt, per a la web del pont."""
    items = inv.get("items") if isinstance(inv.get("items"), list) else []
    carr = inv.get("carregades") if isinstance(inv.get("carregades"), dict) else {}
    usades = {v for r in carr.values() if isinstance(r, dict) for v in r.values() if v}
    out = []
    for it in items:
        if not isinstance(it, dict) or not it.get("uid"):
            continue
        if quantitat(it) <= 0 and it["uid"] not in usades:
            continue
        cs = it.get("colors") if isinstance(it.get("colors"), list) else []
        noms = [c.get("nom") for c in cs if isinstance(c, dict) and c.get("nom")]
        rest = it.get("pes_restant_g")
        out.append({
            "uid": str(it["uid"]),
            "nom": it.get("color_nom") or (" + ".join(noms) if noms else "Sense nom"),
            "material": it.get("material") or "?", "marca": it.get("marca") or "",
            "color": (cs[0].get("hex") if cs and isinstance(cs[0], dict) else None) or it.get("color_hex") or "#9AA0A6",
            "restant": None if rest in (None, "") else num(rest),
            "nominal": nominal(it), "quantitat": quantitat(it),
        })
    return {"bobines": out, "carregades": carr, "actualitzat": inv.get("updatedAt")}


def carrega(inv, pid, ranura, uid, ara):
    """Posa una bobina a una ranura (o la treu). Torna un error o None."""
    if not pid or not ranura:
        return "falta la impressora o la ranura"
    items = inv.get("items") if isinstance(inv.get("items"), list) else []
    it = None
    if uid:
        it = next((x for x in items if isinstance(x, dict) and str(x.get("uid")) == str(uid)), None)
        if it is None:
            return "aquesta bobina ja no és a l'inventari"
    if not isinstance(inv.get("carregades"), dict):
        inv["carregades"] = {}
    if not isinstance(inv.get("carregadesT"), dict):
        inv["carregadesT"] = {}
    t = int(ara * 1000)

    def posa(p, r, valor):
        inv["carregades"].setdefault(p, {})
        inv["carregadesT"].setdefault(p, {})
        if valor:
            inv["carregades"][p][r] = valor
        else:
            inv["carregades"][p].pop(r, None)
        inv["carregadesT"][p][r] = t

    # una bobina només pot ser a un lloc, si no és que n'hi ha més d'una d'iguals
    if it is not None and quantitat(it) <= 1:
        for p, rs in list(inv["carregades"].items()):
            for r, v in list((rs or {}).items()):
                if v == uid and not (p == pid and r == ranura):
                    posa(p, r, None)
    posa(pid, ranura, uid)
    inv["updatedAt"] = iso(ara)
    return None


def fusiona_ranures(entrant, desat):
    """La pàgina desa tot l'inventari de cop. Si mentrestant la web del pont
    ha canviat una ranura, de cada ranura guanya el canvi més nou."""
    dc, dt = desat.get("carregades") or {}, desat.get("carregadesT") or {}
    if not isinstance(dt, dict):
        return
    if not isinstance(entrant.get("carregades"), dict):
        entrant["carregades"] = {}
    if not isinstance(entrant.get("carregadesT"), dict):
        entrant["carregadesT"] = {}
    for p, rs in dt.items():
        for r, t in (rs or {}).items():
            te = num((entrant["carregadesT"].get(p) or {}).get(r))
            if num(t) <= te:
                continue
            v = (dc.get(p) or {}).get(r)
            entrant["carregades"].setdefault(p, {})
            if v:
                entrant["carregades"][p][r] = v
            else:
                entrant["carregades"][p].pop(r, None)
            entrant["carregadesT"].setdefault(p, {})[r] = t


# ---------------------------------------------------------------- fitxers

class Magatzem:
    def __init__(self, carpeta):
        self.carpeta = carpeta
        self.lock = threading.RLock()
        os.makedirs(os.path.join(carpeta, "copies"), exist_ok=True)

    def _cami(self, nom):
        return os.path.join(self.carpeta, nom)

    def llegeix(self, nom):
        with self.lock:
            try:
                with open(self._cami(nom), encoding="utf-8") as f:
                    d = json.load(f)
                return d if isinstance(d, dict) else {}
            except (OSError, ValueError):
                return {}

    def desa(self, nom, dades):
        with self.lock:
            tmp = self._cami(nom) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(dades, f, ensure_ascii=False)
            os.replace(tmp, self._cami(nom))
            if nom == NOM_INVENTARI:
                self._copia_del_dia()

    def _copia_del_dia(self):
        """Una còpia de l'inventari al dia; se'n guarden les darreres 30."""
        dia = time.strftime("%Y-%m-%d")
        carpeta = os.path.join(self.carpeta, "copies")
        desti = os.path.join(carpeta, "inventari-%s.json" % dia)
        if not os.path.exists(desti):
            try:
                shutil.copyfile(self._cami(NOM_INVENTARI), desti)
            except OSError:
                return
            copies = sorted(f for f in os.listdir(carpeta) if f.startswith("inventari-"))
            for f in copies[:-COPIES]:
                try:
                    os.remove(os.path.join(carpeta, f))
                except OSError:
                    pass

    # ---------- el que fa el pont ----------
    def actualitza(self, snaps, ara=None, pont=None):
        """Estat nou de les impressores: consums al dia i, si alguna
        impressió ha acabat, descomptada de la bobina. Torna els grams
        descomptats ara."""
        ara = ara or time.time()
        with self.lock:
            inv = self.llegeix(NOM_INVENTARI)
            imp = self.llegeix(NOM_IMPRESSORES)
            aplica_estat(imp, snaps, inv.get("carregades") or {}, ara)
            if pont:
                imp["pont"] = pont       # perquè l'inventari enllaci amb la gestió
            self.desa(NOM_IMPRESSORES, imp)
            g, canvi = aplica_consums(inv, imp, ara)
            if canvi:
                self.desa(NOM_INVENTARI, inv)
            return g

    def aplica_pendents(self, ara=None):
        """Per quan la pàgina ha desat: si s'ha quedat algun consum per descomptar."""
        ara = ara or time.time()
        with self.lock:
            inv = self.llegeix(NOM_INVENTARI)
            imp = self.llegeix(NOM_IMPRESSORES)
            g, canvi = aplica_consums(inv, imp, ara)
            if canvi:
                self.desa(NOM_INVENTARI, inv)
            return g

    def desa_de_la_pagina(self, entrant):
        with self.lock:
            fusiona_ranures(entrant, self.llegeix(NOM_INVENTARI))
            self.desa(NOM_INVENTARI, entrant)
        self.aplica_pendents()

    def carrega(self, pid, ranura, uid, ara=None):
        ara = ara or time.time()
        with self.lock:
            inv = self.llegeix(NOM_INVENTARI)
            err = carrega(inv, pid, ranura, uid, ara)
            if err:
                return err
            self.desa(NOM_INVENTARI, inv)
            # si ara mateix s'imprimeix d'aquesta ranura sense bobina, els grams hi van
            imp = self.llegeix(NOM_IMPRESSORES)
            canvi = False
            for c in imp.get("consums") or []:
                if (not c.get("final") and c.get("impressora") == pid and c.get("ranura") == ranura
                        and not c.get("bobina") and uid):
                    c["bobina"] = uid
                    canvi = True
            if canvi:
                self.desa(NOM_IMPRESSORES, imp)
            return None

    def resum(self):
        return resum(self.llegeix(NOM_INVENTARI))
