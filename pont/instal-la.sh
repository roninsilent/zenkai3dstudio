#!/usr/bin/env bash
# Instal·la (o actualitza) el pont de les impressores en una màquina Debian,
# Ubuntu o Raspberry Pi OS. S'executa com a root des de dins del repositori:
#
#   bash /opt/zenkai3dstudio/pont/instal-la.sh
#
# Per actualitzar-lo: git pull al repositori i tornar-lo a executar.
# El port de la web es pot canviar amb PORT=9000 bash instal-la.sh
set -euo pipefail

ORIGEN="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESTI=/opt/zenkai-pont
DADES=/var/lib/zenkai-pont
USUARI=zenkai-pont
PORT="${PORT:-8080}"

if [ "$(id -u)" -ne 0 ]; then
  echo "Executa'l com a root (o amb sudo)." >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3
fi
python3 - <<'PY'
import sys
if sys.version_info < (3, 9):
    sys.exit("Cal Python 3.9 o més nou; aquí n'hi ha %d.%d" % sys.version_info[:2])
PY

id "$USUARI" >/dev/null 2>&1 || useradd --system --home-dir "$DADES" --shell /usr/sbin/nologin "$USUARI"
install -d -o "$USUARI" -g "$USUARI" -m 700 "$DADES"
install -d -m 755 "$DESTI" "$DESTI/web"
install -m 644 "$ORIGEN/pont.py" "$ORIGEN/bambu.py" "$ORIGEN/mqtt_mini.py" "$ORIGEN/magatzem.py" "$ORIGEN/gestio.html" "$DESTI/"
# l'inventari és la mateixa pàgina de sempre; el pont li dona zenkai-local.js en lloc de zenkai.js
ARREL="$(dirname "$ORIGEN")"
install -m 644 "$ORIGEN/web/zenkai-local.js" "$ARREL/inventari.html" "$ARREL/zenkai.css" \
  "$ARREL/zenkai-nav.js" "$ARREL/icona.png" "$DESTI/web/"

cat > /etc/systemd/system/zenkai-pont.service <<UNIT
[Unit]
Description=Zenkai3D · pont de les impressores
After=network-online.target
Wants=network-online.target

[Service]
User=$USUARI
ExecStart=/usr/bin/env python3 $DESTI/pont.py --dades $DADES --port $PORT
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=$DADES
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable zenkai-pont >/dev/null 2>&1
systemctl restart zenkai-pont
sleep 2
if systemctl is-active --quiet zenkai-pont; then
  IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
  echo "El pont ja corre."
  echo "  Inventari: http://${IP:-aquesta-maquina}:$PORT/"
  echo "  Gestió:    http://${IP:-aquesta-maquina}:$PORT/pont"
else
  echo "El servei no ha arrencat. Mira-ho amb: journalctl -u zenkai-pont -n 50" >&2
  exit 1
fi
