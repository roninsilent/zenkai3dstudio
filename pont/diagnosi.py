"""Diagnosi de les impressores del pont: què hi ha per FTPS i què contesta
l'MQTT. Llegeix els codis de /dades/config.json; no els escriu enlloc.

    docker exec zenkai-pont python3 diagnosi.py [nom ...]
"""
import json
import os
import socket
import ssl
import struct
import sys
import time

import bambu

CONNACK = {0: "acceptada", 1: "protocol no admès", 2: "identificador rebutjat",
           3: "servei no disponible", 4: "usuari o codi dolents", 5: "no autoritzada"}


def mqtt(ip, codi, port=8883):
    cos = b"\x00\x04MQTT\x04\xc2\x00\x3c"
    for t in (b"diagnosi-zenkai", b"bblp", codi.encode()):
        cos += struct.pack("!H", len(t)) + t
    s = socket.create_connection((ip, port), timeout=10)
    t = bambu._context_tls().wrap_socket(s, server_hostname=ip)
    try:
        t.sendall(bytes([0x10, len(cos)]) + cos)
        r = t.recv(4)
        if len(r) < 4:
            return "ha tancat sense contestar"
        return "CONNACK %d (%s)" % (r[3], CONNACK.get(r[3], "?"))
    finally:
        t.close()


def ftp(ip, codi, port=990, carpetes=("/", "/cache", "/sdcard", "/model", "/data", "/mnt", "/userdata")):
    t0 = time.time()
    f = bambu.FTPSImplicit(context=bambu._context_tls(), timeout=20)
    f.connect(ip, port)
    print("   connexió TLS %.1f s (%s)" % (time.time() - t0, f.sock.version()))
    try:
        f.login("bblp", codi)
        f.prot_p()
        try:
            print("   login correcte; PWD =", f.pwd())
        except Exception as e:  # noqa: BLE001
            print("   login correcte; PWD ->", e)
        for c in carpetes:
            try:
                f.voidcmd("TYPE A")
                linies = []
                f._llegeix_dades("LIST " + c, lambda b: linies.append(b))
                text = b"".join(linies).decode("utf-8", "replace").splitlines()
            except Exception as e:  # noqa: BLE001
                print("   %-10s -> %s" % (c, str(e)[:90]))
                continue
            print("   %-10s -> %d entrades" % (c, len(text)))
            for l in text[:25]:
                print("        " + l[:110])
    finally:
        try:
            f.quit()
        except Exception:  # noqa: BLE001
            f.close()


def informe(ip, serial, codi):
    """Els camps de l'estat que parlen de l'emmagatzematge i del mode."""
    import mqtt_mini
    c = mqtt_mini.ClientMQTT(ip, 8883, "bblp", codi)
    c.connecta()
    try:
        c.subscriu("device/%s/report" % serial)
        c.publica("device/%s/request" % serial, bambu.PUSHALL)
        fi = time.time() + 15
        while time.time() < fi:
            m = c.espera_missatge(1.0)
            if not m:
                continue
            pr = json.loads(m[1]).get("print") or {}
            if "gcode_state" not in pr:
                continue
            claus = sorted(k for k in pr if any(x in k.lower() for x in ("sd", "stor", "print_type", "upload", "file", "model", "net", "home_flag")))
            for k in claus:
                v = pr[k]
                print("   %s = %s" % (k, json.dumps(v)[:120]))
            return
        print("   no ha arribat l'estat complet")
    finally:
        c.tanca()


def sonda(ip):
    """Què hi ha als ports de fitxers, sense xifrar res."""
    for port in (990, 21, 6000):
        try:
            s = socket.create_connection((ip, port), timeout=4)
        except OSError as e:
            print("   port %d: tancat (%s)" % (port, e))
            continue
        s.settimeout(3)
        try:
            d = s.recv(80)
            print("   port %d: obert, diu %r" % (port, d[:60]))
        except socket.timeout:
            print("   port %d: obert, no diu res (espera que comencem)" % port)
        finally:
            s.close()
    for nom, ctx in (("TLS 1.2 nivell 0", "nivell0"), ("TLS 1.3", "13")):
        c = bambu._context_tls()
        if ctx == "nivell0":
            c.set_ciphers("DEFAULT:@SECLEVEL=0")
        else:
            c.maximum_version = ssl.TLSVersion.TLSv1_3
        try:
            t0 = time.time()
            t = c.wrap_socket(socket.create_connection((ip, 990), timeout=15), server_hostname=ip)
            t.settimeout(5)
            print("   %s: %s en %.1f s, diu %r" % (nom, t.version(), time.time() - t0, t.recv(60)))
            t.close()
        except Exception as e:  # noqa: BLE001
            print("   %s: %s" % (nom, e))


def llista_alt(ip, codi):
    f = bambu.FTPSImplicit(context=bambu._context_tls(), timeout=20)
    f.connect(ip, 990)
    try:
        f.login("bblp", codi)
        f.prot_p()
        for cmd in ("NLST /", "MLSD /", "NLST /cache", "LIST -a /"):
            try:
                f.voidcmd("TYPE A")
                trossos = []
                r = f._llegeix_dades(cmd, trossos.append)
                print("   %-12s -> %s | %r" % (cmd, r[:40], b"".join(trossos)[:200]))
            except Exception as e:  # noqa: BLE001
                print("   %-12s -> %s" % (cmd, str(e)[:90]))
    finally:
        f.close()


def main():
    cfg = json.load(open(os.path.join(os.environ.get("ZP_DADES", "/dades"), "config.json")))
    noms = [n.lower() for n in sys.argv[1:] if not n.startswith("-")]
    fondo = "--fondo" in sys.argv
    try:
        feines = json.load(open(os.path.join(os.environ.get("ZP_DADES", "/dades"), "feines.json")))
    except (OSError, ValueError):
        feines = {}
    for p in cfg.get("impressores", []):
        if noms and p.get("nom", "").lower() not in noms:
            continue
        print("== %s (%s)" % (p.get("nom"), p.get("ip")))
        try:
            print("   mqtt:", mqtt(p["ip"], p["codi"]))
        except Exception as e:  # noqa: BLE001
            print("   mqtt: error", e)
        fe = feines.get(p.get("serial")) or {}
        if fe:
            print("   feina: %r · %r" % (fe.get("subtask"), fe.get("gcode")))
        try:
            ftp(p["ip"], p["codi"])
        except Exception as e:  # noqa: BLE001
            print("   ftp: error", type(e).__name__, e)
        if "--estat" in sys.argv:
            try:
                informe(p["ip"], p["serial"], p["codi"])
            except Exception as e:  # noqa: BLE001
                print("   estat: error", e)
        if fondo:
            sonda(p["ip"])
            try:
                llista_alt(p["ip"], p["codi"])
            except Exception as e:  # noqa: BLE001
                print("   ftp alt: error", type(e).__name__, e)


if __name__ == "__main__":
    main()
