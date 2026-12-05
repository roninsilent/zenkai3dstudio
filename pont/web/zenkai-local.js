/* ------------------------------------------------------------------
   zenkai-local.js — fa el paper de zenkai.js quan l'inventari el serveix el
   pont de casa. No hi ha Google ni Drive: les dades són a la mateixa màquina
   que parla amb les impressores, i s'hi arriba amb /api/fitxer/<nom>.

   Exposa les mateixes funcions que fa servir la pàgina (driveFindOrCreate,
   driveLoad, driveLlegeixDe, scheduleDriveSave…) perquè la pàgina no hagi de
   saber on desa. El pont el serveix amb el nom zenkai.js.
   ------------------------------------------------------------------ */
window.ZLOCAL = true;
var CID_KEY = "g_client_id", SKIP_KEY = "g_skip_login";
var gToken = "local", gTokenClient = null, gFileId = null, gCsvId = null, gDriveWriteTimer = null,
    gLastLoad = 0, gSaveFailed = false;

function $g(id){ return document.getElementById(id); }
function hideGate(){ var g = $g("gate"); if(g) g.hidden = true; }
function showLogin(msg){ hideGate(); if(msg && typeof toast === "function") toast(msg); }

function zFonLlista(meva, remota, esborrades){
  if(!Array.isArray(remota) || !Array.isArray(meva)) return [];
  var tinc = {};
  meva.forEach(function(x){ if(x && x.uid) tinc[x.uid] = 1; });
  return remota.filter(function(r){
    return r && r.uid && !tinc[r.uid] && !(esborrades && esborrades[r.uid]);
  });
}
function zdeepMerge(base, extra){
  for(var k in extra){
    if(extra[k] && typeof extra[k]==="object" && !Array.isArray(extra[k]) && base[k]) zdeepMerge(base[k], extra[k]);
    else base[k] = extra[k];
  }
}

/* si el pont té contrasenya i no hi has entrat, et porta a entrar-hi */
function zPorta(r){
  if(r.status === 401){
    location.href = "pont?torna=" + encodeURIComponent(location.pathname + location.hash);
    throw {code:"g_401", status:401};
  }
  if(!r.ok) throw {code:"g_http_"+r.status, status:r.status};
  return r;
}
function zApi(nom){ return "api/fitxer/" + encodeURIComponent(nom); }

function driveFindOrCreate(name){ return Promise.resolve(name); }
function driveLoad(nom){
  return fetch(zApi(nom), {cache:"no-store"}).then(zPorta)
    .then(function(r){ return r.text(); })
    .then(function(t){ try{ return t ? JSON.parse(t) : {}; }catch(e){ return {}; } });
}
function driveLlegeixDe(nom){
  return driveLoad(nom).then(function(d){ return (d && Object.keys(d).length) ? d : null; })
    .catch(function(){ return null; });
}
function driveSaveCSV(){ return Promise.resolve(); }

/* Abans de desar, rellegeixo el que hi ha al pont i hi afegeixo el que no
   tinc: la web del pont també hi escriu (les ranures, els descomptes). */
function scheduleDriveSave(){
  if(!gFileId) return;
  clearTimeout(gDriveWriteTimer);
  gDriveWriteTimer = setTimeout(function(){
    var abans = ZCFG.mergeRemote
      ? driveLoad(gFileId).then(function(d){
          var n = 0;
          try{ n = ZCFG.mergeRemote(d || {}) || 0; }catch(e){ n = 0; }
          if(n) toast(n===1 ? "He afegit 1 bobina que hi havia al pont" : "He afegit "+n+" bobines que hi havia al pont");
        }).catch(function(){})
      : Promise.resolve();
    abans.then(function(){
      return fetch(zApi(gFileId), {method:"PUT", headers:{"Content-Type":"application/json"},
                                   body:JSON.stringify(ZCFG.getPayload())}).then(zPorta);
    }).then(function(){ gSaveFailed = false; gLastLoad = Date.now(); })
      .catch(function(e){
        gSaveFailed = true;
        if(!(e && e.status===401)) toast("No he pogut desar al pont ara mateix; ho torno a provar quan canviïs alguna cosa.");
      });
  }, 600);
}

/* si tornes a la pàgina, rellegeixo el pont: pot ser que la web del pont
   o una impressió acabada hi hagin canviat coses */
document.addEventListener("visibilitychange", function(){
  if(document.visibilityState !== "visible" || !gFileId || !ZCFG.refreshRemote) return;
  if(Date.now() - gLastLoad < 20000) return;
  driveLoad(gFileId).then(function(d){
    gLastLoad = Date.now();
    var canviat = false;
    try{ canviat = !!ZCFG.refreshRemote(d || {}); }catch(e){ canviat = false; }
    if(canviat) toast("Actualitzat amb els últims canvis");
  }).catch(function(){});
});

function gateInit(){
  hideGate();
  var ab = $g("acctbar"); if(ab) ab.hidden = true;
  gFileId = ZCFG.jsonName;
  driveLoad(gFileId).then(function(data){
    var had = false; gLastLoad = Date.now();
    try{ had = ZCFG.applyPayload(data || {}); }catch(e){}
    ZCFG.boot();
    if(!had) scheduleDriveSave();
  }).catch(function(e){
    if(e && e.status===401) return;
    toast("No arribo al pont: ara es desa només en aquest aparell.");
    ZCFG.boot();
  });
}
gateInit();

/* ---------------- pista de pestanyes que no caben ---------------- */
(function(){
  var w = document.querySelector(".navwrap"), n = w && w.querySelector("nav");
  if(!w || !n) return;
  function mira(){ w.classList.toggle("hi-ha-mes", n.scrollWidth - n.clientWidth - n.scrollLeft > 6); }
  n.addEventListener("scroll", mira);
  window.addEventListener("resize", mira);
  setTimeout(mira, 60); mira();
})();
