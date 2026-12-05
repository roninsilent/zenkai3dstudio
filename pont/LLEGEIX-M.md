# La passarel·la de les impressores

Un servei petit, en un Docker de casa, que escolta les impressores Bambu Lab per la xarxa local i, mentre imprimeixen, explica a l'inventari de filament de GitHub quants grams porta gastats cada ranura. A l'inventari tries quina bobina hi ha a cada ranura de l'AMS (o a l'extern) de cada impressora. No depèn del Home Assistant ni del núvol de Bambu, i el contenidor només porta Python, sense res més.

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
3. **El Docker.** A la màquina on tinguis Docker (a Portainer: Stacks › Add stack), desplega [`docker-compose.yml`](docker-compose.yml). Es construeix sol des d'aquest repositori, va amb la xarxa de la màquina (perquè les impressores s'anuncien amb difusió UDP) i guarda la configuració en un volum. Des de la consola: `docker compose -f docker-compose.yml up -d --build`.

   Si no tens Docker, també hi ha un contenidor LXC sense Docker: a la consola del Proxmox, `bash -c "$(wget -qO- https://raw.githubusercontent.com/roninsilent/zenkai3dstudio/main/pont/crea-lxc.sh)"` (allà la web va al port 8080).
4. **La web de gestió**, a `http://IP-DE-LA-MÀQUINA:8090`:
   - Enganxa-hi l'adreça de l'Apps Script.
   - Les impressores de la xarxa surten soles (el pont escolta els seus anuncis): prem «Afegeix-la» i escriu-hi el codi d'accés de la pantalla. Si el router els canvia la IP, el pont la segueix.
   - Prem «Envia l'estat ara»: a l'inventari, a la pestanya Impressores, hi han d'aparèixer.
5. Tria quina bobina de l'inventari hi ha a cada ranura, a la web del pont o a l'inventari: van al mateix lloc, i de cada ranura guanya el canvi més nou. El botó «Obre l'inventari» porta directament a la pestanya Impressores, i l'inventari enllaça a la web del pont.

## Coses a saber

- Fixa al router la IP de la màquina del Docker.
- Si el contenidor viu al mateix Proxmox que el Home Assistant i el Proxmox es penja, el pont s'atura amb ell. A l'inventari surt un avís quan una impressora fa més de 12 minuts que no diu res.
- Si apuntes les peces al registre d'impressions, apaga-hi el descompte automàtic. Si no, cada peça sortiria dues vegades de la bobina.
- Actualitzar: tornar a desplegar l'stack reconstruint la imatge (`docker compose up -d --build`).
- Registre: `docker logs -f zenkai-pont`, o a la mateixa web de gestió. La configuració, amb els codis d'accés, és al volum de dades (`config.json`).
