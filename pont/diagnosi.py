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


def main():
    cfg = json.load(open(os.path.join(os.environ.get("ZP_DADES", "/dades"), "config.json")))
    noms = [n.lower() for n in sys.argv[1:]]
    for p in cfg.get("impressores", []):
        if noms and p.get("nom", "").lower() not in noms:
            continue
        print("== %s (%s)" % (p.get("nom"), p.get("ip")))
        try:
            print("   mqtt:", mqtt(p["ip"], p["codi"]))
        except Exception as e:  # noqa: BLE001
            print("   mqtt: error", e)
        try:
            ftp(p["ip"], p["codi"])
        except Exception as e:  # noqa: BLE001
            print("   ftp: error", type(e).__name__, e)


if __name__ == "__main__":
    main()
