#!/usr/bin/env bash
# Crea al Proxmox un contenidor Debian 12 petit només per al pont de les
# impressores i l'hi instal·la. S'executa a la consola del Proxmox (el node),
# com a root:
#
#   bash -c "$(wget -qO- https://raw.githubusercontent.com/roninsilent/zenkai3dstudio/main/pont/crea-lxc.sh)"
#
# Es pot ajustar amb variables abans de l'ordre, per exemple:
#   CTID=150 DISC=local-zfs IP=192.168.88.95/24 GW=192.168.88.1 bash crea-lxc.sh
set -euo pipefail

CTID="${CTID:-$(pvesh get /cluster/nextid)}"
NOM="${NOM:-zenkai-pont}"
DISC="${DISC:-local-lvm}"          # on va el disc del contenidor
PLANTILLES="${PLANTILLES:-local}"  # on es guarden les plantilles
XARXA="${XARXA:-vmbr0}"
MEM="${MEM:-512}"
IP="${IP:-dhcp}"                   # o una adreça fixa, amb GW
GW="${GW:-}"
REPO="${REPO:-https://github.com/roninsilent/zenkai3dstudio}"

command -v pct >/dev/null || { echo "Això s'executa a la consola del Proxmox." >&2; exit 1; }

echo "Busco la plantilla de Debian 12…"
pveam update >/dev/null
PLANTILLA="$(pveam available --section system | awk '/debian-12-standard/ {print $2}' | sort -V | tail -1)"
[ -n "$PLANTILLA" ] || { echo "No trobo la plantilla de Debian 12." >&2; exit 1; }
pveam list "$PLANTILLES" | grep -q "$PLANTILLA" || pveam download "$PLANTILLES" "$PLANTILLA"

NET="name=eth0,bridge=$XARXA,ip=$IP"
[ -n "$GW" ] && NET="$NET,gw=$GW"

echo "Creo el contenidor $CTID ($NOM)…"
pct create "$CTID" "$PLANTILLES:vztmpl/$PLANTILLA" \
  --hostname "$NOM" --cores 1 --memory "$MEM" --swap 256 \
  --rootfs "$DISC:4" --net0 "$NET" \
  --unprivileged 1 --features nesting=1 --onboot 1 --start 1

echo "Espero que tingui xarxa…"
for _ in $(seq 1 30); do
  ADR="$(pct exec "$CTID" -- hostname -I 2>/dev/null | awk '{print $1}')"
  [ -n "$ADR" ] && break
  sleep 2
done
[ -n "${ADR:-}" ] || { echo "El contenidor no agafa adreça. Revisa la xarxa ($XARXA)." >&2; exit 1; }

echo "Hi instal·lo el pont…"
pct exec "$CTID" -- bash -c "
  set -e
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git python3 ca-certificates avahi-daemon >/dev/null
  # avahi dona el nom $NOM.local a la xarxa; en un contenidor no privilegiat
  # cal treure-li el límit de processos o no arrenca
  sed -i 's/^rlimit-nproc/#rlimit-nproc/' /etc/avahi/avahi-daemon.conf || true
  systemctl restart avahi-daemon || true
  rm -rf /opt/zenkai3dstudio
  git clone --depth 1 '$REPO' /opt/zenkai3dstudio
  bash /opt/zenkai3dstudio/pont/instal-la.sh
"

echo
echo "Fet. Contenidor $CTID."
echo "  Inventari: http://$ADR:8080/"
echo "  Gestió:    http://$ADR:8080/pont"
echo "  (a casa també http://$NOM.local:8080/; amb la VPN, fes servir l'adreça IP)"
echo "Per actualitzar-lo més endavant:"
echo "  pct exec $CTID -- bash -c 'cd /opt/zenkai3dstudio && git pull && bash pont/instal-la.sh'"
