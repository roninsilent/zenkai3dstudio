/* ------------------------------------------------------------------
   Zenkai3D · la bústia entre les impressores i l'inventari de filament.

   El pont de casa (pont/pont.py) sap què fan les impressores però no pot
   escriure al Drive amb els permisos de l'inventari, i l'inventari (una
   pàgina de GitHub) no pot parlar amb res de casa. Aquest script fa de
   bústia: el pont li envia l'estat de cada impressora amb un POST i ell
   l'escriu a zenkai3d-impressores.json, que l'inventari llegeix.

   Va al compte zenkai3dstudio@gmail.com, publicat com a aplicació web:
     Executa com a: jo · Qui hi té accés: qualsevol persona.
   La clau no l'escriu ningú: el pont en genera una i la porta a cada
   crida (?clau=…). La primera que arriba es queda a les propietats de
   l'script (CLAU) i a partir d'aquí només s'accepta aquella. Per lligar-lo
   a un pont nou, esborra la propietat CLAU a la configuració del projecte.

   Regles del fitxer:
   - No el crea mai. El crea l'inventari, perquè amb drive.file l'app només
     veu els fitxers que ha creat ella. Si n'hi ha més d'una còpia amb el
     mateix nom, les escriu totes.
   - Només l'escriu aquest script. L'inventari el llegeix i apunta a part
     (al seu fitxer) quins consums ja ha descomptat.
   ------------------------------------------------------------------ */

var NOM_IMPRESSORES = 'zenkai3d-impressores.json';
var NOM_INVENTARI = 'zenkai3d-inventari.json';
var ACTIUS = ['running', 'pause'];                 /* hi passa filament */
var COMENCANT = ['prepare', 'slicing', 'init'];    /* encara no, però és una impressió nova */
var DIES_HISTORIAL = 120;

function doPost(e) {
  /* les eines de GitHub demanen un testimoni de Google nou (zenkai-sessio.js) */
  var previ = null;
  try { previ = JSON.parse(e.postData.contents); } catch (err) {}
  if (previ && previ.accio === 'testimoni') return testimoni(previ);

  if (!clauBona(e)) return resposta({ ok: false, error: 'clau' });
  var cos;
  try { cos = JSON.parse(e.postData.contents); }
  catch (err) { return resposta({ ok: false, error: 'el cos no és JSON' }); }

  var lock = LockService.getScriptLock();
  if (!lock.tryLock(25000)) return resposta({ ok: false, error: 'ocupat' });
  try {
    var ara = new Date();
    var invFitxers = totsElsFitxers(NOM_INVENTARI);
    var inv = llegeixElMesNou(invFitxers) || {};

    /* el pont vol la llista de bobines */
    if (cos.accio === 'inventari') return resposta({ ok: true, inventari: resumInventari(inv) });

    /* el pont posa una bobina a una ranura: va al fitxer de l'inventari,
       amb l'hora, perquè l'app sàpiga quin canvi és més nou */
    if (cos.accio === 'carrega') {
      if (!invFitxers.length) return resposta({ ok: false, error: 'no trobo ' + NOM_INVENTARI });
      var err = aplicaCarrega(inv, cos, ara);
      if (err) return resposta({ ok: false, error: err });
      var txtInv = JSON.stringify(inv);
      invFitxers.forEach(function (f) { f.setContent(txtInv); });
      return resposta({ ok: true, inventari: resumInventari(inv) });
    }

    /* l'estat de les impressores */
    var fitxers = totsElsFitxers(NOM_IMPRESSORES);
    if (!fitxers.length) {
      return resposta({ ok: false, inventari: resumInventari(inv), error: "Encara no hi ha " + NOM_IMPRESSORES +
        ": obre l'inventari un cop amb el compte de Google i el crearà." });
    }
    var dades = llegeixElMesNou(fitxers) || {};
    aplica(dades, cos, inv.carregades || {}, ara);
    var txt = JSON.stringify(dades);
    fitxers.forEach(function (f) { f.setContent(txt); });
    return resposta({ ok: true, inventari: resumInventari(inv) });
  } finally {
    lock.releaseLock();
  }
}

/* Obrir l'adreça al navegador serveix per comprovar que tot lliga. */
function doGet(e) {
  if (!clauBona(e)) return resposta({ ok: false, error: 'clau' });
  var fitxers = totsElsFitxers(NOM_IMPRESSORES);
  var dades = fitxers.length ? (llegeixElMesNou(fitxers) || {}) : null;
  var imp = dades && dades.impressores ? dades.impressores : {};
  return resposta({
    ok: !!fitxers.length,
    fitxer: fitxers.length ? (fitxers.length + ' còpia/es') : 'no hi és: obre l\'inventari',
    actualitzat: dades ? dades.actualitzat || null : null,
    impressores: Object.keys(imp).map(function (k) {
      return { nom: imp[k].nom, estat: imp[k].estat, vist: imp[k].vist };
    })
  });
}

/* ---------------- la lògica (sense Drive, per poder-la provar) ---------------- */

function aplica(dades, cos, carregades, ara) {
  var araTxt = ara.toISOString();
  dades.versio = 1;
  if (!dades.impressores || typeof dades.impressores !== 'object') dades.impressores = {};
  if (!Array.isArray(dades.consums)) dades.consums = [];
  /* on és la web de gestió del pont, perquè l'inventari hi pugui enllaçar */
  if (cos && cos.pont && cos.pont.web) {
    dades.pont = { web: String(cos.pont.web), versio: String(cos.pont.versio || ''), vist: araTxt,
      arrencat: cos.pont.arrencat ? String(cos.pont.arrencat) : null,
      reinici_t: num(cos.pont.reinici_t) || null,
      reinici_error: num(cos.pont.reinici_error) || null };
  }

  (cos && Array.isArray(cos.impressores) ? cos.impressores : []).forEach(function (p) {
    if (!p || !p.id) return;
    var id = String(p.id);
    var ant = dades.impressores[id] || {};
    var estat = String(p.estat || 'unknown').toLowerCase();
    var progres = num(p.progres);
    var pesos = {};
    if (p.pesos && typeof p.pesos === 'object') {
      Object.keys(p.pesos).forEach(function (k) {
        var g = num(p.pesos[k]);
        if (g > 0) pesos[k] = g;
      });
    }
    var rr = Array.isArray(p.ranures) ? p.ranures.filter(function (s) { return typeof s === 'string'; }).slice(0, 40) : [];
    var reg = {
      id: id,
      nom: String(p.nom || ant.nom || id),
      ranures: rr.length ? rr : (ant.ranures || []),
      estat: estat,
      progres: progres,
      pes: num(p.pes),
      pesos: pesos,
      vist: araTxt,
      impressio: ant.impressio || null,
      oberta: !!ant.oberta,
      inici: ant.inici || null
    };

    var actiu = ACTIUS.indexOf(estat) >= 0;
    var comenca = COMENCANT.indexOf(estat) >= 0;

    /* Una impressió nova: comença sense que n'hi hagués cap d'oberta, o el
       progrés ha tornat enrere de cop (n'ha començat una altra sense que
       haguem vist l'aturada). */
    var nova = (actiu || comenca) && (!reg.oberta ||
      (actiu && ant.progres != null && progres + 5 < num(ant.progres)));
    if (nova) {
      if (reg.oberta) tanca(dades, id, reg.impressio, 'nova', null, araTxt);
      reg.impressio = id + '|' + araTxt;
      reg.oberta = true;
      reg.inici = araTxt;
    }

    if (reg.oberta && actiu) {
      Object.keys(pesos).forEach(function (ranura) {
        var total = pesos[ranura];
        var cid = reg.impressio + '|' + ranura;
        var c = troba(dades.consums, cid);
        if (!c) {
          c = { id: cid, impressio: reg.impressio, impressora: id, ranura: ranura,
                bobina: null, g: 0, total: total, final: false, inici: reg.inici };
          dades.consums.push(c);
        }
        if (c.final) return;
        c.nomImpressora = reg.nom;
        c.total = total;
        c.g = Math.round(total * Math.max(0, Math.min(100, progres)) / 10) / 10;
        c.actualitzat = araTxt;
        if (!c.bobina) c.bobina = bobinaCarregada(carregades, id, ranura);
      });
    }

    /* S'ha acabat: si ha anat bé, la peça sencera; si no, fins on ha arribat.
       «offline» i «unknown» no diuen res: no hi toco. */
    if (reg.oberta && (estat === 'finish' || estat === 'failed' || estat === 'idle')) {
      tanca(dades, id, reg.impressio, estat, estat === 'finish' ? pesos : null, araTxt, carregades);
      reg.oberta = false;
    }

    dades.impressores[id] = reg;
  });

  /* fora el que ja és vell */
  var limit = ara.getTime() - DIES_HISTORIAL * 86400000;
  dades.consums = dades.consums.filter(function (c) {
    if (!c || !c.final) return true;
    var t = Date.parse(c.acabat || c.actualitzat || c.inici || '');
    return !(t < limit);
  });
  dades.actualitzat = araTxt;
  return dades;
}

function tanca(dades, impressora, impressio, com, pesosFinals, araTxt, carregades) {
  if (!impressio) return;
  dades.consums = dades.consums.filter(function (c) {
    if (c.impressio !== impressio || c.final) return true;
    if (pesosFinals) {
      var t = num(pesosFinals[c.ranura]);
      c.total = t > 0 ? t : c.total;
      c.g = Math.round(num(c.total) * 10) / 10;
    }
    if (!c.bobina && carregades) c.bobina = bobinaCarregada(carregades, impressora, c.ranura);
    c.final = true;
    c.com = com;
    c.acabat = araTxt;
    return num(c.g) >= 0.5;   /* una ranura que al final no ha gastat res, fora */
  });
}

/* Què hi ha a l'inventari, en curt: el que el pont necessita per ensenyar
   i triar bobines. Res de fotos ni notes. */
function resumInventari(inv) {
  var items = Array.isArray(inv.items) ? inv.items : [];
  var carr = (inv.carregades && typeof inv.carregades === 'object') ? inv.carregades : {};
  var usades = {};
  Object.keys(carr).forEach(function (p) {
    Object.keys(carr[p] || {}).forEach(function (r) { if (carr[p][r]) usades[carr[p][r]] = 1; });
  });
  return {
    bobines: items.filter(function (it) {
      return it && it.uid && (quantitat(it) > 0 || usades[it.uid]);
    }).map(function (it) {
      var cs = Array.isArray(it.colors) ? it.colors : [];
      var noms = cs.map(function (c) { return c && c.nom; }).filter(Boolean);
      var rest = it.pes_restant_g;
      return {
        uid: String(it.uid),
        nom: it.color_nom || (noms.length ? noms.join(' + ') : 'Sense nom'),
        material: it.material || '?',
        marca: it.marca || '',
        color: (cs[0] && cs[0].hex) || it.color_hex || '#9AA0A6',
        restant: (rest === null || rest === undefined || rest === '') ? null : num(rest),
        nominal: num(it.pes_net_nominal_g) || 1000,
        quantitat: quantitat(it)
      };
    }),
    carregades: carr,
    /* el que l'inventari demana al pont (per ara, reiniciar-se) */
    ordre: (inv.settings && inv.settings.pont && typeof inv.settings.pont === 'object') ? inv.settings.pont : null,
    actualitzat: inv.updatedAt || null
  };
}

function aplicaCarrega(inv, cos, ara) {
  var pid = String(cos.impressora || ''), ranura = String(cos.ranura || '');
  var uid = cos.bobina ? String(cos.bobina) : null;
  if (!pid || !ranura) return 'falta la impressora o la ranura';
  var items = Array.isArray(inv.items) ? inv.items : [];
  var it = null;
  if (uid) {
    it = items.filter(function (x) { return x && x.uid === uid; })[0];
    if (!it) return "aquesta bobina ja no és a l'inventari";
  }
  if (!inv.carregades || typeof inv.carregades !== 'object') inv.carregades = {};
  if (!inv.carregadesT || typeof inv.carregadesT !== 'object') inv.carregadesT = {};
  var t = ara.getTime();
  function posa(p, r, valor) {
    if (!inv.carregades[p]) inv.carregades[p] = {};
    if (!inv.carregadesT[p]) inv.carregadesT[p] = {};
    if (valor) inv.carregades[p][r] = valor; else delete inv.carregades[p][r];
    inv.carregadesT[p][r] = t;
  }
  /* una bobina només pot ser a un lloc, si no és que n'hi ha més d'una d'iguals */
  if (it && quantitat(it) <= 1) {
    Object.keys(inv.carregades).forEach(function (p) {
      Object.keys(inv.carregades[p] || {}).forEach(function (r) {
        if (inv.carregades[p][r] === uid && !(p === pid && r === ranura)) posa(p, r, null);
      });
    });
  }
  posa(pid, ranura, uid);
  inv.updatedAt = ara.toISOString();
  return null;
}

function quantitat(it) {
  var q = (it.quantitat === null || it.quantitat === undefined) ? 1 : Number(it.quantitat);
  return isFinite(q) ? Math.max(0, Math.round(q)) : 1;
}

function bobinaCarregada(carregades, impressora, ranura) {
  var c = carregades && carregades[impressora];
  return (c && c[ranura]) ? String(c[ranura]) : null;
}

function troba(llista, id) {
  for (var i = 0; i < llista.length; i++) if (llista[i] && llista[i].id === id) return llista[i];
  return null;
}

function num(v) {
  var n = typeof v === 'number' ? v : parseFloat(String(v == null ? '' : v).replace(',', '.'));
  return isFinite(n) ? n : 0;
}

/* ---------------- Drive i resposta ---------------- */

function clauBona(e) {
  var props = PropertiesService.getScriptProperties();
  var clau = props.getProperty('CLAU');
  var donada = e && e.parameter ? String(e.parameter.clau || '') : '';
  if (!clau) {
    /* la primera clau prou llarga que arriba és la del pont */
    if (donada.length < 24) return false;
    props.setProperty('CLAU', donada);
    return true;
  }
  return donada === clau;
}

function totsElsFitxers(nom) {
  var it = DriveApp.getFilesByName(nom), out = [];
  while (it.hasNext()) {
    var f = it.next();
    if (!f.isTrashed()) out.push(f);
  }
  return out;
}

function llegeixElMesNou(fitxers) {
  if (!fitxers || !fitxers.length) return null;
  var f = fitxers.slice().sort(function (a, b) {
    return b.getLastUpdated().getTime() - a.getLastUpdated().getTime();
  })[0];
  try { return JSON.parse(f.getBlob().getDataAsString('UTF-8') || '{}'); }
  catch (err) { return {}; }
}

/* ---------------- la sessió llarga de les eines ----------------
   Cada aparell que ha entrat un cop amb Google té una clau i n'ha apuntat el
   resum (SHA-256) a zenkai3d-dispositius.json. Amb la clau, li dono un
   testimoni de Google nou sense que hagi de tornar a passar per la finestra
   de Google. Per treure un aparell, n'hi ha prou d'esborrar-ne la línia. */
var NOM_DISPOSITIUS = 'zenkai3d-dispositius.json';

function testimoni(cos) {
  if (!dispositiuBo(String(cos.dispositiu || ''))) return resposta({ ok: false, error: 'dispositiu' });
  return resposta({
    ok: true,
    t: ScriptApp.getOAuthToken(),
    email: Session.getEffectiveUser().getEmail(),
    scope: 'https://www.googleapis.com/auth/drive https://www.googleapis.com/auth/userinfo.email'
  });
}

function resumHex(text) {
  return Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, text, Utilities.Charset.UTF_8)
    .map(function (b) { return ('0' + (b & 0xff).toString(16)).slice(-2); }).join('');
}

function resumsDispositius(fresc) {
  var cache = CacheService.getScriptCache();
  var c = fresc ? null : cache.get('dispositius');
  if (c !== null) return c ? c.split(',') : [];
  var hs = [];
  totsElsFitxers(NOM_DISPOSITIUS).forEach(function (f) {
    try {
      var d = JSON.parse(f.getBlob().getDataAsString() || '{}');
      (Array.isArray(d.dispositius) ? d.dispositius : []).forEach(function (x) {
        if (x && /^[0-9a-f]{64}$/.test(String(x.h))) hs.push(String(x.h));
      });
    } catch (err) {}
  });
  cache.put('dispositius', hs.join(','), 300);
  return hs;
}

function dispositiuBo(clau) {
  if (!/^[0-9a-f]{64}$/.test(clau)) return false;
  var h = resumHex('zenkai-dispositiu|' + clau);
  /* un aparell acabat d'apuntar encara no és a la memòria cau */
  return resumsDispositius(false).indexOf(h) >= 0 || resumsDispositius(true).indexOf(h) >= 0;
}

/* Per autoritzar els permisos nous: escull-la a dalt i prem «Executar». */
function autoritza() {
  Logger.log(Session.getEffectiveUser().getEmail() + ' · ' + (ScriptApp.getOAuthToken() ? 'testimoni a punt' : 'sense testimoni'));
}

function resposta(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
