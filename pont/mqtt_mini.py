"""Un client MQTT 3.1.1 mínim sobre TLS, només amb la biblioteca estàndard.

Fa el que cal per escoltar una impressora Bambu: connectar-se amb usuari i
contrasenya, subscriure's a un tema, publicar amb QoS 0 i mantenir viva la
connexió. Res de QoS 1/2 ni de sessions persistents: la impressora no ho
necessita i així no cal instal·lar res a la màquina del pont.
"""

import os
import socket
import ssl
import struct
import threading
import time


class ErrorMQTT(Exception):
    pass


def _cadena(s):
    b = s.encode("utf-8") if isinstance(s, str) else bytes(s)
    return struct.pack("!H", len(b)) + b


def _longitud(n):
    out = bytearray()
    while True:
        byte = n % 128
        n //= 128
        if n:
            byte |= 0x80
        out.append(byte)
        if not n:
            return bytes(out)


class ClientMQTT:
    def __init__(self, host, port, usuari, contrasenya, keepalive=30, timeout=10):
        self.host = host
        self.port = port
        self.usuari = usuari
        self.contrasenya = contrasenya
        self.keepalive = keepalive
        self.timeout = timeout
        self.sock = None
        self._buf = bytearray()
        self._pid = 0
        self._lock = threading.Lock()
        self._darrer_envia = 0.0
        self._darrer_rep = 0.0

    # ---------- connexió ----------
    def connecta(self):
        ctx = ssl.create_default_context()
        # La impressora porta un certificat propi: no el podem validar contra
        # cap autoritat pública. La connexió va xifrada igualment.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        cru = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self.sock = ctx.wrap_socket(cru, server_hostname=self.host)
        self.sock.settimeout(self.timeout)
        self._buf = bytearray()

        flags = 0x02  # clean session
        if self.usuari is not None:
            flags |= 0x80
        if self.contrasenya is not None:
            flags |= 0x40
        variable = _cadena("MQTT") + bytes([4, flags]) + struct.pack("!H", self.keepalive)
        payload = _cadena("zenkai-pont-" + os.urandom(4).hex())
        if self.usuari is not None:
            payload += _cadena(self.usuari)
        if self.contrasenya is not None:
            payload += _cadena(self.contrasenya)
        self._envia(0x10, variable + payload)

        tipus, cos = self._llegeix_paquet(espera=self.timeout)
        if tipus != 0x20 or len(cos) < 2:
            raise ErrorMQTT("la impressora no ha respost bé a la connexió")
        if cos[1] != 0:
            motius = {4: "el codi d'accés no és bo", 5: "el codi d'accés no és bo, o la impressora no accepta connexions locals"}
            raise ErrorMQTT(motius.get(cos[1], "connexió rebutjada (codi %d)" % cos[1]))
        self._darrer_rep = time.time()

    def tanca(self):
        try:
            if self.sock:
                self._envia(0xE0, b"")
        except Exception:
            pass
        try:
            if self.sock:
                self.sock.close()
        finally:
            self.sock = None

    # ---------- ordres ----------
    def subscriu(self, tema):
        self._pid = (self._pid % 65535) + 1
        self._envia(0x82, struct.pack("!H", self._pid) + _cadena(tema) + b"\x00")

    def publica(self, tema, dades):
        if isinstance(dades, str):
            dades = dades.encode("utf-8")
        self._envia(0x30, _cadena(tema) + dades)

    # ---------- bucle ----------
    def espera_missatge(self, espera=1.0):
        """Torna (tema, bytes) quan arriba un PUBLISH, o None si no n'arriba cap.
        S'encarrega dels PING; llença ErrorMQTT si la connexió s'ha perdut."""
        ara = time.time()
        if ara - self._darrer_envia > self.keepalive * 0.5:
            self._envia(0xC0, b"")
        if ara - self._darrer_rep > self.keepalive * 2.5:
            raise ErrorMQTT("la impressora fa massa estona que no respon")
        tipus, cos = self._llegeix_paquet(espera=espera)
        if tipus is None:
            return None
        self._darrer_rep = time.time()
        if tipus & 0xF0 == 0x30:
            qos = (tipus >> 1) & 0x03
            n = struct.unpack("!H", cos[:2])[0]
            tema = cos[2:2 + n].decode("utf-8", "replace")
            inici = 2 + n + (2 if qos else 0)
            if qos == 1:  # per si de cas: confirmem-lo
                self._envia(0x40, cos[2 + n:4 + n])
            return tema, bytes(cos[inici:])
        return None  # SUBACK, PINGRESP i companyia

    # ---------- baix nivell ----------
    def _envia(self, cap, cos):
        if not self.sock:
            raise ErrorMQTT("no connectat")
        paquet = bytes([cap]) + _longitud(len(cos)) + cos
        with self._lock:
            try:
                self.sock.sendall(paquet)
            except OSError as e:
                raise ErrorMQTT("s'ha tallat la connexió: %s" % e)
        self._darrer_envia = time.time()

    def _paquet_del_buffer(self):
        b = self._buf
        if len(b) < 2:
            return None
        mult, n, i = 1, 0, 1
        while True:
            if i >= len(b):
                return None
            byte = b[i]
            n += (byte & 0x7F) * mult
            mult *= 128
            i += 1
            if not byte & 0x80:
                break
            if i > 4:
                raise ErrorMQTT("paquet malformat")
        if len(b) < i + n:
            return None
        tipus = b[0]
        cos = bytes(b[i:i + n])
        del b[:i + n]
        return tipus, cos

    def _llegeix_paquet(self, espera):
        fins = time.time() + espera
        while True:
            p = self._paquet_del_buffer()
            if p:
                return p
            queda = fins - time.time()
            if queda <= 0:
                return None, None
            self.sock.settimeout(max(0.05, queda))
            try:
                tros = self.sock.recv(65536)
            except (socket.timeout, ssl.SSLWantReadError):
                return None, None
            except OSError as e:
                raise ErrorMQTT("s'ha tallat la connexió: %s" % e)
            if not tros:
                raise ErrorMQTT("la impressora ha tancat la connexió")
            self._buf.extend(tros)
