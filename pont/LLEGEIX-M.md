# El pont de les impressores

Un sol servei en una màquina de casa (un contenidor del Proxmox). Escolta les impressores Bambu Lab per la xarxa local, guarda l'inventari de filament i el serveix per web. Mentre una peça s'imprimeix, l'inventari mostra el que porta gastat cada bobina; quan acaba, la descompta. No hi ha Google, ni Drive, ni Apps Script pel mig.

```
impressores ──MQTT i FTPS (xarxa de casa)──▶ pont ──web──▶ mòbil i ordinador
```

- `http://IP:8080/` és l'inventari, la mateixa pàgina de sempre, que ara desa al pont.
- `http://IP:8080/pont` és la gestió: impressores, ranures, registre i contrasenya.

## Com funciona

- L'estat, la capa i el tant per cent arriben per MQTT (port 8883). El progrés va per capes, que s'acosta més al material gastat que el tant per cent de la pantalla.
- Els grams de la peça surten del 3MF que la impressora té guardat. El pont el baixa per FTPS (port 990) quan comença cada impressió.
- Quina ranura fa servir cada filament ho diu `ams_mapping`, que la impressora envia quan comença.
- Les impressores s'anuncien a la xarxa (port UDP 2021). El pont les mostra perquè les afegeixis només amb el codi d'accés, i en segueix la IP si el router la canvia.
- Les dades són a `/var/lib/zenkai-pont/`: `zenkai3d-inventari.json`, `zenkai3d-impressores.json` i `config.json` (amb els codis d'accés, que només llegeix el servei). Cada dia es fa una còpia de l'inventari a `copies/` i se'n guarden les darreres 30.
- Si el pont es reinicia a mitja impressió, recupera la feina de `feines.json`.

## Posar-lo en marxa

A la consola del Proxmox (el node, com a root):

```
bash -c "$(wget -qO- https://raw.githubusercontent.com/roninsilent/zenkai3dstudio/main/pont/crea-lxc.sh)"
```

Crea un contenidor Debian 12 petit (1 nucli, 512 MB, 4 GB) que s'engega amb el Proxmox, hi instal·la el pont i en acabar diu les adreces. A casa també respon com a `zenkai-pont.local`. Per donar-li una IP fixa, posa-la davant de l'ordre: `IP=192.168.88.95/24 GW=192.168.88.1 bash -c "$(wget …)"` (mira abans que estigui lliure).

En una Raspberry Pi o qualsevol Debian: `git clone` del repositori i `sudo bash pont/instal-la.sh`.

Després, a la gestió del pont, afegeix les impressores. A l'inventari, a «Importa», pots carregar-hi l'inventari d'abans.

## Coses a saber

- Si el contenidor viu al mateix Proxmox que es penja, el pont s'atura amb ell. L'inventari avisa quan una impressora fa més de 12 minuts que no diu res.
- L'inventari de GitHub Pages i el registre d'impressions continuen amb les dades del Drive; el del pont va a part.
- Actualitzar: `pct exec ID -- bash -c 'cd /opt/zenkai3dstudio && git pull && bash pont/instal-la.sh'`.
- Registre del servei: `journalctl -u zenkai-pont -f`.
