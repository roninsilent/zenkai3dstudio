# El pont de les impressores

Un servei petit que escolta les impressores Bambu Lab per la xarxa de casa i, mentre imprimeixen, explica a l'inventari de filament quants grams porta gastats cada ranura. No depèn del Home Assistant ni del núvol de Bambu. Només necessita Python 3.9 o més nou, que Debian ja porta.

```
impressora ──MQTT i FTPS (xarxa local)──▶ pont ──POST──▶ Apps Script ──▶ zenkai3d-impressores.json ──▶ inventari
```

- L'estat, la capa i el tant per cent arriben per MQTT (port 8883).
- Els grams de la peça surten del 3MF que la impressora té guardat. El pont el baixa per FTPS (port 990) quan comença cada impressió i llegeix `Metadata/slice_info.config`.
- Quina ranura fa servir cada filament ho diu `ams_mapping`, que la impressora envia quan comença.
- El progrés va per capes, que s'acosta més al material gastat que el tant per cent de la pantalla.
- Si el pont es reinicia a mitja impressió, recupera la feina de `feines.json`.

## Posar-lo en marxa

1. **L'Apps Script.** A script.google.com, amb zenkai3dstudio@gmail.com, fes un projecte nou i enganxa-hi `apps-script.gs`. Publica'l com a aplicació web (s'executa com a tu; hi pot accedir qualsevol persona) i copia l'adreça que acaba en `/exec`. No cal posar-hi cap clau: el pont en genera una (`clau` a la seva configuració) i l'script es queda la primera que li arriba. Per lligar-lo a un pont nou, esborra la propietat `CLAU` del projecte.
2. **L'inventari.** Obre'l un cop amb la sessió de Google: crea `zenkai3d-impressores.json` al Drive. L'Apps Script no el crea mai, perquè l'inventari només veu els fitxers que ha fet ell.
3. **La màquina.** A la consola del Proxmox:
   ```
   bash -c "$(wget -qO- https://raw.githubusercontent.com/roninsilent/zenkai3dstudio/main/pont/crea-lxc.sh)"
   ```
   Crea un contenidor Debian 12 (1 nucli, 512 MB, 4 GB), l'engega amb el Proxmox i hi instal·la el pont. En acabar diu l'adreça. A casa també respon com a `zenkai-pont.local`. Per triar-li una IP fixa, posa-la davant de l'ordre: `IP=192.168.88.95/24 GW=192.168.88.1 bash -c "$(wget …)"` (mira abans que estigui lliure). En una Raspberry Pi o qualsevol Debian, en canvi: `git clone` del repositori i `sudo bash pont/instal-la.sh`.
4. **La web de gestió**, a `http://IP-DE-LA-MÀQUINA:8080`:
   - Enganxa-hi l'adreça de l'Apps Script.
   - Les impressores de la xarxa surten soles (el pont escolta els seus anuncis): prem «Afegeix-la» i escriu-hi el codi d'accés de la pantalla. Si el router els canvia la IP, el pont la segueix.
   - Prem «Envia l'estat ara»: a l'inventari, a la pestanya Impressores, hi han d'aparèixer.
5. Tria quina bobina de l'inventari hi ha a cada ranura, a la web del pont o a l'inventari: van al mateix lloc, i de cada ranura guanya el canvi més nou. El botó «Obre l'inventari» porta directament a la pestanya Impressores, i l'inventari enllaça a la web del pont.

## Coses a saber

- Fixa al router la IP de les impressores i la del contenidor.
- Si el contenidor viu al mateix Proxmox que el Home Assistant i el Proxmox es penja, el pont s'atura amb ell. A l'inventari surt un avís quan una impressora fa més de 12 minuts que no diu res.
- Si apuntes les peces al registre d'impressions, apaga-hi el descompte automàtic. Si no, cada peça sortiria dues vegades de la bobina.
- Actualitzar: `cd /opt/zenkai3dstudio && git pull && bash pont/instal-la.sh` (des del Proxmox: `pct exec ID -- bash -c '…'`).
- Registre del servei: `journalctl -u zenkai-pont -f`. La configuració, amb els codis d'accés, és a `/var/lib/zenkai-pont/config.json` (només la llegeix el servei).
