/* ------------------------------------------------------------------
   zenkai-sessio.js — que Google no demani d'entrar cada hora.

   Una pàgina de GitHub no pot guardar res que duri més d'una hora: el
   testimoni que dona Google caduca i, per tenir-ne un altre, cal tornar a
   passar per la finestra de Google.

   La sortida és l'Apps Script de l'estudi (el mateix que fa de bústia per
   al pont de les impressores). Corre com a zenkai3dstudio@gmail.com i pot
   donar un testimoni nou quan vulgui, sense preguntar res. Només el dona
   als aparells que hi han entrat un cop amb Google:

     1. La primera vegada s'entra amb Google, com sempre.
     2. Aleshores l'aparell es fa una clau a l'atzar, se la queda i n'apunta
        el resum (SHA-256, mai la clau) a zenkai3d-dispositius.json, al Drive.
     3. Quan el testimoni caduca, l'aparell envia la clau a l'Apps Script i
        en rep un de nou, sense cap finestra.

   Tancar la sessió esborra la clau de l'aparell i el seu resum del fitxer.
   ------------------------------------------------------------------ */
(function (w) {
  var URL = "https://script.google.com/macros/s/AKfycbzb_TbEEzEt_SKj4jkFunwRPcGSOHlkyUy3ZfpGkFdu33qHvMEsxVLu6wmNegRyXfZ0cg/exec";
  var COMPTE = "zenkai3dstudio@gmail.com";
  var NOM = "zenkai3d-dispositius.json";
  var K_CLAU = "z_dispositiu_" + COMPTE, K_PERFIL = "z_perfil_" + COMPTE;
  var DRIVE = "https://www.googleapis.com/auth/drive";
  var DRIVE_FILE = "https://www.googleapis.com/auth/drive.file";
  var API = "https://www.googleapis.com/drive/v3/files";
  var PUJA = "https://www.googleapis.com/upload/drive/v3/files";
  var DURADA = 25 * 60 * 1000;   /* el de l'Apps Script pot venir ja començat: en compto poc */

  function ls(k, v) {
    try {
      if (v === undefined) return localStorage.getItem(k);
      if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, v);
    } catch (e) {}
    return null;
  }
  function hex(buf) {
    return Array.prototype.map.call(new Uint8Array(buf), function (x) { return ("0" + x.toString(16)).slice(-2); }).join("");
  }
  function resum(clau) {
    return crypto.subtle.digest("SHA-256", new TextEncoder().encode("zenkai-dispositiu|" + clau)).then(hex);
  }
  function novaClau() {
    var a = new Uint8Array(32);
    crypto.getRandomValues(a);
    return hex(a.buffer);
  }
  function nomAparell() {
    var u = navigator.userAgent || "";
    var so = /iPhone/.test(u) ? "iPhone" : /iPad/.test(u) ? "iPad" : /Android/.test(u) ? "Android" :
      /Mac OS X/.test(u) ? "Mac" : /Windows/.test(u) ? "Windows" : /Linux/.test(u) ? "Linux" : "aparell";
    var nav = /Edg\//.test(u) ? "Edge" : /Chrome\//.test(u) ? "Chrome" : /Firefox\//.test(u) ? "Firefox" :
      /Safari\//.test(u) ? "Safari" : "navegador";
    return so + " · " + nav;
  }

  /* el Drive, amb el testimoni que se li passi */
  function crida(token, url, opts) {
    opts = opts || {};
    opts.headers = Object.assign({}, opts.headers, { Authorization: "Bearer " + token });
    return fetch(url, opts).then(function (r) {
      if (!r.ok) throw new Error("Drive " + r.status);
      return r;
    });
  }
  function copies(token) {
    var q = encodeURIComponent("name='" + NOM + "' and trashed=false");
    return crida(token, API + "?q=" + q + "&fields=files(id)&spaces=drive")
      .then(function (r) { return r.json(); })
      .then(function (d) { return (d.files || []).map(function (f) { return f.id; }); });
  }
  function llegeix(token, id) {
    return crida(token, API + "/" + id + "?alt=media")
      .then(function (r) { return r.text(); })
      .then(function (t) {
        var d = null;
        try { d = t ? JSON.parse(t) : null; } catch (e) {}
        if (!d || typeof d !== "object") d = {};
        if (!Array.isArray(d.dispositius)) d.dispositius = [];
        return d;
      });
  }
  function escriu(token, id, d) {
    return crida(token, PUJA + "/" + id + "?uploadType=media", {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(d)
    });
  }
  function crea(token, d) {
    var b = "zenkai3dsessio";
    var cos = "--" + b + "\r\nContent-Type: application/json\r\n\r\n" + JSON.stringify({ name: NOM }) +
      "\r\n--" + b + "\r\nContent-Type: application/json\r\n\r\n" + JSON.stringify(d) + "\r\n--" + b + "--";
    return crida(token, PUJA + "?uploadType=multipart", {
      method: "POST", headers: { "Content-Type": "multipart/related; boundary=" + b }, body: cos
    });
  }
  /* aplica un canvi a totes les còpies del fitxer (o en crea una si no n'hi ha cap) */
  function canvia(token, fn, creaSiNo) {
    return copies(token).then(function (ids) {
      if (!ids.length) {
        if (!creaSiNo) return null;
        var d = { dispositius: [] };
        fn(d);
        return crea(token, d);
      }
      return Promise.all(ids.map(function (id) {
        return llegeix(token, id).then(function (d) { fn(d); return escriu(token, id, d); });
      }));
    });
  }

  var Z = {
    COMPTE: COMPTE,
    /* només per al compte de l'estudi, que és el de l'Apps Script */
    actiu: function (email) {
      return String(email || "").trim().toLowerCase() === COMPTE &&
        !!(w.crypto && crypto.subtle && w.fetch && w.TextEncoder);
    },
    teClau: function () { return !!ls(K_CLAU); },
    perfil: function () {
      try { return JSON.parse(ls(K_PERFIL) || "{}") || {}; } catch (e) { return {}; }
    },
    desaPerfil: function (email, foto) {
      ls(K_PERFIL, JSON.stringify({ email: email || "", foto: foto || "" }));
    },
    /* Els permisos que falten a un testimoni. Un de tot el Drive també val on
       en demanen només els fitxers propis. */
    falten: function (te, calen) {
      var t = String(te || "").split(/\s+/), tot = t.indexOf(DRIVE) >= 0;
      return String(calen || "").split(/\s+/).filter(Boolean).filter(function (s) {
        return t.indexOf(s) < 0 && !(tot && s === DRIVE_FILE);
      });
    },
    /* Després d'entrar amb Google: l'aparell es queda una clau i n'apunta el
       resum al Drive. Si ja en tenia, no cal. */
    registra: function (token) {
      if (!token || ls(K_CLAU)) return Promise.resolve(false);
      var clau = novaClau();
      return resum(clau).then(function (h) {
        return canvia(token, function (d) {
          d.dispositius = d.dispositius.filter(function (x) { return x && x.h && x.h !== h; });
          d.dispositius.push({ h: h, nom: nomAparell(), creat: new Date().toISOString() });
        }, true);
      }).then(function () { ls(K_CLAU, clau); return true; });
    },
    /* Un testimoni nou, sense finestres. Si l'Apps Script ja no coneix
       l'aparell (l'han tret del fitxer), s'oblida la clau i caldrà entrar. */
    renova: function () {
      var clau = ls(K_CLAU);
      if (!clau) return Promise.reject(new Error("aquest aparell encara no té clau"));
      return fetch(URL, { method: "POST", body: JSON.stringify({ accio: "testimoni", dispositiu: clau }) })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (!d || !d.ok || !d.t) {
            if (d && d.error === "dispositiu") ls(K_CLAU, null);
            throw new Error((d && d.error) || "l'Apps Script no ha donat cap testimoni");
          }
          return { t: d.t, scope: d.scope || (DRIVE + " https://www.googleapis.com/auth/userinfo.email"),
                   email: d.email || COMPTE, fins: Date.now() + DURADA };
        });
    },
    DURADA: DURADA,
    /* Tancar la sessió: fora la clau d'aquí i el seu resum del Drive. */
    oblida: function (token) {
      var clau = ls(K_CLAU);
      ls(K_CLAU, null);
      if (!clau || !token) return Promise.resolve();
      return resum(clau).then(function (h) {
        return canvia(token, function (d) {
          d.dispositius = d.dispositius.filter(function (x) { return x && x.h !== h; });
        });
      }).catch(function () {});
    }
  };
  w.ZSESSIO = Z;
})(window);
