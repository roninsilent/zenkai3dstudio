/* ------------------------------------------------------------------
   editor-motor.js — la part de l'editor de clips que fa la feina:
   mirar el clip, trobar el ritme de la pista, decidir què se'n queda i
   muntar el Reel. Tot passa dins del navegador amb WebCodecs: el vídeo
   no surt mai del Mac. Només viatgen fotogrames petits cap a Claude.

   Llegeix i escriu amb Mediabunny (vendor/, MPL-2.0).
   ------------------------------------------------------------------ */
import * as MB from "./vendor/mediabunny-1.66.5.min.mjs";

export const FPS = 30;
export const AMPLE = 1080;
export const ALT = 1920;
const RATIO = AMPLE / ALT;

/* ================================================================
   Què sap fer aquest navegador
   ================================================================ */
export async function suport() {
  var r = {
    webcodecs: typeof VideoEncoder !== "undefined" && typeof VideoDecoder !== "undefined" &&
               typeof AudioDecoder !== "undefined",
    carpetes: typeof window.showDirectoryPicker === "function",
    h264: false, audio: null
  };
  if (!r.webcodecs) return r;
  try { r.h264 = await MB.canEncodeVideo("avc", { width: AMPLE, height: ALT, quality: MB.QUALITY_HIGH, frameRate: FPS }); }
  catch (e) { r.h264 = false; }
  /* AAC és el que demanen Instagram i YouTube. Si el navegador no en sap
     fer (Chrome a Linux, per exemple), Opus dins de l'MP4 com a pla B. */
  for (var codec of ["aac", "opus"]) {
    try {
      if (await MB.canEncodeAudio(codec, { numberOfChannels: 2, sampleRate: 48000, quality: MB.QUALITY_HIGH })) {
        r.audio = codec; break;
      }
    } catch (e) {}
  }
  return r;
}

/* ================================================================
   Obrir un clip
   ================================================================ */
async function obre(file) {
  var input = new MB.Input({ formats: MB.ALL_FORMATS, source: new MB.BlobSource(file) });
  try {
    var vt = await input.getPrimaryVideoTrack();
    if (!vt) throw new Error("Aquest fitxer no té vídeo.");
    if (!(await vt.canDecode())) {
      var codec = await vt.getCodec();
      throw new Error("Aquest navegador no sap llegir el vídeo (" + (codec || "còdec desconegut") + "). Prova-ho amb Chrome.");
    }
    var at = await input.getPrimaryAudioTrack();
    if (at && !(await at.canDecode())) at = null;
    var durada = await input.computeDuration();
    var W = await vt.getDisplayWidth(), H = await vt.getDisplayHeight();
    return { input: input, vt: vt, at: at, durada: durada, W: W, H: H };
  } catch (e) {
    input.dispose();
    throw e;
  }
}

function tela(w, h) {
  var c = document.createElement("canvas");
  c.width = w; c.height = h;
  return c;
}
function aJpeg(canvas, q) {
  if (canvas.toDataURL) return canvas.toDataURL("image/jpeg", q);
  var c = tela(canvas.width, canvas.height);
  c.getContext("2d").drawImage(canvas, 0, 0);
  return c.toDataURL("image/jpeg", q);
}
function clamp(x, a, b) { return x < a ? a : x > b ? b : x; }
function quantil(arr, q) {
  var a = arr.filter(function (x) { return isFinite(x); }).sort(function (x, y) { return x - y; });
  if (!a.length) return 0;
  return a[Math.min(a.length - 1, Math.max(0, Math.floor(q * (a.length - 1))))];
}

/* ================================================================
   Analitzar un clip: moviment, nitidesa, llum, so i fotogrames per a Claude
   ================================================================ */
export async function analitza(file, opts) {
  opts = opts || {};
  var avisa = opts.onProgres || function () {};
  var atura = opts.atura || function () { return false; };
  var c = await obre(file);
  try {
    var durada = c.durada, W = c.W, H = c.H;
    if (!(durada > 0.3)) throw new Error("El clip és massa curt.");

    /* Dues mostres per segon en clips curts; en els llargs, 480 en total.
       Un postprocessat de 18 minuts queda en una cada 2,25 s. */
    var n = Math.max(24, Math.min(480, Math.round(durada * 2)));
    var temps = [];
    for (var i = 0; i < n; i++) temps.push(Math.min(durada - 0.04, (i + 0.5) * durada / n));

    var apaisat = W >= H;
    var aw = apaisat ? 128 : Math.max(16, Math.round(128 * W / H));
    var ah = apaisat ? Math.max(16, Math.round(128 * H / W)) : 128;
    var sink = new MB.CanvasSink(c.vt, { width: aw, height: ah, fit: "fill", poolSize: 2 });
    var t2 = tela(aw, ah), ctx = t2.getContext("2d", { willReadFrequently: true });
    var ant = null, mostres = [], k = 0;

    for await (var w of sink.canvasesAtTimestamps(temps)) {
      if (atura()) throw new Error("Aturat");
      var t = temps[k++];
      if (!w) { mostres.push({ t: t, mov: 0, nit: 0, llum: 0, cx: 0.5, cp: 0, so: 0 }); continue; }
      ctx.drawImage(w.canvas, 0, 0, aw, ah);
      var px = ctx.getImageData(0, 0, aw, ah).data;
      var g = new Float32Array(aw * ah), suma = 0;
      for (var q = 0, p = 0; q < g.length; q++, p += 4) {
        var v = 0.299 * px[p] + 0.587 * px[p + 1] + 0.114 * px[p + 2];
        g[q] = v; suma += v;
      }
      /* nitidesa: el laplacià mitjà. Un pla mogut o desenfocat en té poc */
      var lap = 0, nl = 0;
      for (var y = 1; y < ah - 1; y++) {
        for (var x = 1; x < aw - 1; x++) {
          var j = y * aw + x;
          lap += Math.abs(4 * g[j] - g[j - 1] - g[j + 1] - g[j - aw] - g[j + aw]);
          nl++;
        }
      }
      /* moviment respecte de la mostra anterior, i on passa (per al retall) */
      var mov = 0, cx = 0.5, cp = 0;
      if (ant) {
        var sx = 0, sw = 0;
        for (var yy = 0; yy < ah; yy++) {
          for (var xx = 0; xx < aw; xx++) {
            var jj = yy * aw + xx, d = Math.abs(g[jj] - ant[jj]);
            mov += d;
            if (d > 18) { sx += xx * d; sw += d; }
          }
        }
        mov /= g.length;
        if (sw > 0) { cx = sx / sw / (aw - 1); cp = sw / g.length; }
      }
      ant = g;
      mostres.push({ t: t, mov: mov, nit: nl ? lap / nl : 0, llum: suma / g.length, cx: cx, cp: cp, so: 0 });
      avisa(0.65 * k / n, "Mirant el moviment");
    }
    if (mostres.length > 1) mostres[0].mov = mostres[1].mov;

    /* el so: volum mitjà a cada tram */
    if (c.at) {
      var sumes = new Float64Array(n), comptes = new Float64Array(n);
      var asink = new MB.AudioBufferSink(c.at);
      for await (var wa of asink.buffers(0, durada)) {
        if (atura()) throw new Error("Aturat");
        var b = wa.buffer, sr = b.sampleRate, ch = b.getChannelData(0);
        for (var o = 0; o < ch.length; o += 512) {
          var tt = wa.timestamp + o / sr;
          var bi = clamp(Math.floor(tt / durada * n), 0, n - 1);
          var fi = Math.min(ch.length, o + 512), s = 0;
          for (var u = o; u < fi; u++) s += ch[u] * ch[u];
          sumes[bi] += s; comptes[bi] += fi - o;
        }
        avisa(0.65 + 0.2 * clamp(wa.timestamp / durada, 0, 1), "Escoltant el so");
      }
      for (var bb = 0; bb < n; bb++) mostres[bb].so = comptes[bb] ? Math.sqrt(sumes[bb] / comptes[bb]) : 0;
    }

    /* fotogrames per a Claude i per a la tira de la revisió */
    var fotoT = triaFotos(mostres, durada);
    var fsink = new MB.CanvasSink(c.vt, apaisat ? { width: 512 } : { height: 512 });
    var fotos = [], f = 0;
    for await (var wf of fsink.canvasesAtTimestamps(fotoT)) {
      var tf = fotoT[f++];
      if (wf) fotos.push({ t: tf, url: aJpeg(wf.canvas, 0.74) });
      avisa(0.85 + 0.15 * f / fotoT.length, "Triant fotogrames");
    }

    return { durada: durada, W: W, H: H, teSo: !!c.at, mostres: mostres, fotos: fotos };
  } finally {
    c.input.dispose();
  }
}

/* 12 repartits, l'últim segon i els quatre moments de més moviment */
function triaFotos(mostres, durada) {
  var ts = [];
  for (var i = 0; i < 12; i++) ts.push((i + 0.5) * durada / 12);
  ts.push(Math.max(0, durada - 0.15));
  var pics = mostres.slice(1, -1).filter(function (m, i) {
    return m.mov >= mostres[i].mov && m.mov >= mostres[i + 2].mov;
  }).sort(function (a, b) { return b.mov - a.mov; });
  var sep = durada / 20, triats = [];
  for (var p of pics) {
    if (triats.length >= 4) break;
    if (triats.every(function (x) { return Math.abs(x - p.t) > sep; })) triats.push(p.t);
  }
  ts = ts.concat(triats).sort(function (a, b) { return a - b; });
  var net = [];
  ts.forEach(function (t) {
    if (!net.length || t - net[net.length - 1] > durada / 40) net.push(clamp(t, 0, Math.max(0, durada - 0.05)));
  });
  return net;
}

/* ================================================================
   La pista: tempo, on cau cada cop i on sona més fort
   ================================================================ */
export async function decodificaPista(file) {
  var buf = await file.arrayBuffer();
  var ac = new OfflineAudioContext(2, 48000, 48000);
  return await ac.decodeAudioData(buf);
}

export function analitzaPista(audio) {
  var sr = audio.sampleRate, n = audio.length, nc = audio.numberOfChannels;
  var mono = new Float32Array(n);
  for (var c = 0; c < nc; c++) {
    var d = audio.getChannelData(c);
    for (var i = 0; i < n; i++) mono[i] += d[i] / nc;
  }
  var hop = Math.max(64, Math.round(sr * 0.0058));   /* uns 6 ms */
  var fr = Math.floor(n / hop);
  var dt = hop / sr;
  if (fr < 200) return { bpm: 120, periode: 0.5, beats: [], compas: 0, durada: n / sr, energia: [], fiable: false };

  /* energia total i de greus (el bombo), en logaritme */
  var eT = new Float32Array(fr), eB = new Float32Array(fr);
  var a = Math.exp(-2 * Math.PI * 150 / sr), lp = 0;
  for (var f = 0; f < fr; f++) {
    var st = 0, sb = 0;
    for (var k = f * hop, kf = k + hop; k < kf; k++) {
      var x = mono[k];
      lp = a * lp + (1 - a) * x;
      st += x * x; sb += lp * lp;
    }
    eT[f] = Math.log(1e-10 + st / hop);
    eB[f] = Math.log(1e-10 + sb / hop);
  }
  var on = new Float32Array(fr), onB = new Float32Array(fr);
  for (f = 1; f < fr; f++) {
    onB[f] = Math.max(0, eB[f] - eB[f - 1]);
    on[f] = Math.max(0, eT[f] - eT[f - 1]) + onB[f];
  }
  /* treure la mitjana local perquè els passatges forts no ho tapin tot */
  var mig = Math.round(0.35 / dt), acc = 0, net = new Float32Array(fr);
  for (f = 0; f < fr; f++) {
    acc += on[f];
    if (f >= mig) acc -= on[f - mig];
    net[f] = Math.max(0, on[f] - acc / Math.min(f + 1, mig));
  }

  /* tempo: autocorrelació entre 70 i 180 bpm, amb preferència suau pels 120 */
  var lmin = Math.floor(60 / 180 / dt), lmax = Math.ceil(60 / 70 / dt);
  var millor = lmin, mv = -1, ac = [];
  for (var l = lmin; l <= lmax; l++) {
    var s = 0;
    for (f = 0; f + l < fr; f++) s += net[f] * net[f + l];
    var bpm = 60 / (l * dt);
    var pes = Math.exp(-0.5 * Math.pow(Math.log2(bpm / 120) / 0.9, 2));
    ac[l] = s * pes;
    if (ac[l] > mv) { mv = ac[l]; millor = l; }
  }
  var lag = millor;
  if (millor > lmin && millor < lmax) {
    var y0 = ac[millor - 1], y1 = ac[millor], y2 = ac[millor + 1], den = y0 - 2 * y1 + y2;
    if (den < 0) lag = millor + 0.5 * (y0 - y2) / den;
  }

  /* afinar període i fase amb una pinta sobre tot el tema: un error de 5 ms
     per cop són 200 ms de desfasament al cap de 40 cops */
  function val(pos) {
    var i0 = Math.floor(pos);
    if (i0 < 0 || i0 + 1 >= fr) return 0;
    var r = pos - i0;
    return net[i0] * (1 - r) + net[i0 + 1] * r;
  }
  var bestP = lag, bestF = 0, bestS = -1;
  for (var pp = lag * 0.985; pp <= lag * 1.015; pp += lag * 0.0005) {
    for (var ph = 0; ph < pp; ph += 1) {
      var sc = 0;
      for (var pos = ph; pos < fr; pos += pp) sc += val(pos);
      if (sc > bestS) { bestS = sc; bestP = pp; bestF = ph; }
    }
  }
  var periode = bestP * dt;
  var beats = [];
  for (var pos2 = bestF; pos2 < fr; pos2 += bestP) beats.push(pos2 * dt);

  /* el primer temps del compàs: el que té més bombo dels quatre */
  var compas = 0, cb = -1;
  for (var o = 0; o < 4; o++) {
    var sb2 = 0;
    for (var bi = o; bi < beats.length; bi += 4) {
      var fi0 = Math.round(beats[bi] / dt);
      for (var dd = -2; dd <= 2; dd++) sb2 += onB[clamp(fi0 + dd, 0, fr - 1)] || 0;
    }
    if (sb2 > cb) { cb = sb2; compas = o; }
  }

  /* energia per mig segon, per triar el tram que sona més */
  var bloc = Math.round(sr * 0.5), energia = [];
  for (var e0 = 0; e0 < n; e0 += bloc) {
    var se = 0, ef = Math.min(n, e0 + bloc);
    for (var q = e0; q < ef; q++) se += mono[q] * mono[q];
    energia.push(Math.sqrt(se / Math.max(1, ef - e0)));
  }

  /* fiabilitat: quant destaca la pinta guanyadora sobre una de desfasada */
  var desf = 0;
  for (var pos3 = bestF + bestP / 2; pos3 < fr; pos3 += bestP) desf += val(pos3);
  var fiable = bestS > desf * 1.25;

  return { bpm: Math.round(600 / periode) / 10, periode: periode, beats: beats, compas: compas,
           durada: n / sr, energia: energia, fiable: fiable };
}

/* On entra la pista: a l'inici d'un compàs, on el tram de durada T sona més fort */
export function triaIniciPista(info, T) {
  if (!info || !info.beats.length) return 0;
  var millor = 0, ms = -1;
  for (var i = info.compas; i < info.beats.length; i += 4) {
    var b = info.beats[i];
    if (b + T > info.durada - 0.3) break;
    var i0 = Math.floor(b / 0.5), i1 = Math.max(i0 + 1, Math.floor((b + T) / 0.5));
    var s = 0;
    for (var k = i0; k < i1 && k < info.energia.length; k++) s += info.energia[k];
    s /= (i1 - i0);
    if (s > ms * 1.02) { ms = s; millor = b; }
  }
  return millor;
}

/* ================================================================
   El pla: quins trossos, en quin ordre i a quina velocitat
   ================================================================ */
/* Durada del "pols" en què es talla: un cop, o dos si el tema va molt de pressa */
export function polsDe(info) {
  var P = info && info.periode ? info.periode : 0.5;
  while (P < 0.36) P *= 2;
  return P;
}
/* 2 o 4 polsos, el que quedi més a prop de la durada que es busca */
function pulsos(P, objectiu) {
  return Math.abs(2 * P - objectiu) <= Math.abs(4 * P - objectiu) ? 2 : 4;
}

/* La puntuació de cada mostra segons el tipus de clip */
function puntuacions(A, tipus, moments) {
  var M = A.mostres, D = A.durada;
  var movs = M.map(function (m) { return m.mov; });
  var p90m = quantil(movs, 0.9) || 1, medm = quantil(movs, 0.5) || 0.001;
  var p75n = quantil(M.map(function (m) { return m.nit; }), 0.75) || 1;
  var p90s = quantil(M.map(function (m) { return m.so; }), 0.9) || 1e-6;
  var sig = Math.max(1.5, D / 60);
  return M.map(function (m) {
    var mv = clamp(m.mov / p90m, 0, 1.5);
    var nt = clamp(m.nit / p75n, 0, 1.5);
    var so = A.teSo ? clamp(m.so / p90s, 0, 1.5) : 0;
    var fosc = m.llum < 22 ? 1 : 0;
    var tall = (m.mov > 5 * medm && m.mov > 25) ? 1 : 0;
    var s;
    if (tipus === "peca") {
      s = 1 - Math.abs(mv - 0.35) * 1.4 + 0.6 * Math.min(nt, 1.2) - (nt < 0.5 ? 0.8 : 0);
    } else if (tipus === "collab") {
      s = 0.5 * mv + 0.7 * so + 0.25 * Math.min(nt, 1) - (nt < 0.45 ? 0.6 : 0);
    } else {
      s = 0.9 * mv + 0.35 * so + 0.25 * Math.min(nt, 1) - (nt < 0.45 ? 0.6 : 0);
    }
    s -= 0.8 * fosc;
    (moments || []).forEach(function (mo) {
      var pes = clamp(+mo.pes || 0, 0, 1), dt = m.t - (+mo.segon || 0);
      s += 1.2 * pes * Math.exp(-dt * dt / (2 * sig * sig));
    });
    return { t: m.t, s: s, tall: tall };
  });
}

function finestra(punts, t, len) {
  var s = 0, n = 0, talls = 0;
  for (var p of punts) {
    if (p.t < t) continue;
    if (p.t > t + len) break;
    s += p.s; n++;
    if (p.tall && p.t > t + len * 0.15 && p.t < t + len * 0.85) talls++;
  }
  if (!n) {
    /* finestra més estreta que el pas entre mostres: la mostra més propera */
    var prop = null, dm = Infinity;
    for (var q of punts) { var d = Math.abs(q.t - (t + len / 2)); if (d < dm) { dm = d; prop = q; } }
    return prop ? prop.s : 0;
  }
  return s / n - 0.7 * talls;
}

function soroll(i, v) {
  var x = Math.sin(i * 12.9898 + v * 78.233) * 43758.5453;
  return x - Math.floor(x);
}

/* On centrar el retall d'un tros: on hi ha moviment */
function centreDe(A, ini, fi) {
  var sx = 0, sw = 0;
  A.mostres.forEach(function (m) {
    if (m.t >= ini && m.t <= fi && m.cp > 0) { sx += m.cx * m.cp; sw += m.cp; }
  });
  return sw > 0.002 ? clamp(sx / sw, 0.15, 0.85) : 0.5;
}

/*
  o = {
    analisi, tipus, objectiu (s), pista (info de analitzaPista o null),
    ganxo: {segon} o null, moments: [{segon, pes}], variant: 0, evita: [segons]
  }
  Torna { P, T, segments: [{ini, fi, p, out, cx, ganxo}] }
*/
export function planifica(o) {
  var A = o.analisi, D = A.durada, tipus = o.tipus || "postprocessat";
  var P = polsDe(o.pista);
  var U = Math.max(8, Math.round((o.objectiu || 15) / P / 4) * 4);
  var hp = pulsos(P, 2.0);
  var marge = 0.08;

  /* clip curt: no hi ha prou material per a tot el Reel a velocitat real */
  if (tipus !== "timelapse" && D < (U - hp) * P * 1.15) {
    U = Math.max(4, Math.floor((D * 0.9) / P / 2) * 2 + hp);
  }

  var segs = [];
  var hookLen = hp * P;
  var punts = puntuacions(A, tipus, o.moments);

  /* ---- el ganxo: el moment que fa aturar el dit ---- */
  var gIni;
  if (o.ganxo && isFinite(+o.ganxo.segon)) {
    gIni = clamp(+o.ganxo.segon - hookLen * 0.3, 0, Math.max(0, D - hookLen - marge));
  } else if (tipus === "timelapse") {
    gIni = Math.max(0, D - hookLen - 0.12);
  } else {
    var des = tipus === "postprocessat" ? D * 0.7 : 0, bs = -Infinity;
    gIni = Math.max(0, D - hookLen - marge);
    for (var tg = des; tg <= D - hookLen - marge; tg += Math.max(0.25, D / 300)) {
      var sc = finestra(punts, tg, hookLen);
      if (sc > bs) { bs = sc; gIni = tg; }
    }
  }
  var gFi = Math.min(D, gIni + Math.min(hookLen, D));
  segs.push({ ini: gIni, fi: gFi, p: hp, ganxo: true });

  /* ---- timelapse: el ganxo i tota la impressió accelerada ---- */
  if (tipus === "timelapse") {
    var cosP = U - hp;
    var vel = D / (cosP * P);
    if (vel < 1) {
      cosP = Math.max(2, Math.floor(D / P / 2) * 2);
      vel = D / (cosP * P);
    }
    segs.push({ ini: 0, fi: D, p: cosP });
    return tanca(A, segs, P);
  }

  /* ---- la resta: moments a velocitat real, i alguna drecera accelerada ---- */
  var wp = pulsos(P, 2.4);
  var R = U - hp;
  var K = Math.max(1, Math.floor(R / wp));
  var sobra = R - K * wp;
  var len = wp * P;

  /* si el clip és poc més llarg que el que cal, un sol tros seguit */
  if (D <= R * P * 1.25 || len >= D) {
    var millorTros = function (tot) {
      var ini = 0, mi = -Infinity, pas = Math.max(0.1, (D - tot) / 50);
      for (var ti = 0; ti <= D - tot + 1e-6; ti += pas) {
        var sci = finestra(punts, ti, tot);
        if (sci > mi) { mi = sci; ini = ti; }
      }
      return ini;
    };
    var tot = Math.min(D, R * P);
    var millorIni = millorTros(tot);
    if (gIni < millorIni + tot && gFi > millorIni) {
      /* el ganxo cauria dins del mateix tros i es veuria dues vegades
         seguides: millor un sol tros, una mica més llarg */
      tot = Math.min(D, U * P);
      millorIni = millorTros(tot);
      segs = [];
    }
    R = Math.max(2, Math.floor(tot / P));
    segs.push({ ini: millorIni, fi: millorIni + R * P, p: R });
    return tanca(A, segs, P);
  }

  var volDreceres = (tipus === "peca") ? 0 : Math.floor(K / 3);
  var evita = o.evita || [];
  var variant = o.variant || 0;

  function tria(m) {
    var pas = Math.max(0.25, D / 400);
    var cands = [];
    var idx = 0;
    for (var t = 0; t <= D - len - marge; t += pas) {
      var s = finestra(punts, t, len);
      evita.forEach(function (e) { if (Math.abs(t + len / 2 - e) < len) s -= 0.6; });
      if (variant) s += 0.25 * soroll(idx, variant);
      cands.push({ t: t, s: s });
      idx++;
    }
    cands.sort(function (a, b) { return b.s - a.s; });
    var sep = Math.max(len * 1.2, D / (m * 2.5));
    var triats = [];
    /* tres passades: separats i lluny del ganxo; només lluny del ganxo;
       i, si el clip no dona per més, el que sigui sense repetir */
    [[sep, true], [len, true], [len, false]].forEach(function (pas) {
      for (var c of cands) {
        if (triats.length >= m) break;
        if (pas[1] && Math.abs(c.t - gIni) < len * 0.9) continue;
        if (triats.every(function (x) { return Math.abs(x.t - c.t) >= pas[0]; })) triats.push(c);
      }
    });
    return triats.sort(function (a, b) { return a.t - b.t; });
  }

  var triats, dreceres = [];
  for (var f = volDreceres; f >= 0; f--) {
    triats = tria(K - f);
    var forats = [];
    for (var i = 0; i + 1 < triats.length; i++) {
      var a0 = triats[i].t + len, a1 = triats[i + 1].t;
      if (a1 - a0 >= 4 * len) forats.push({ i: i, a0: a0, a1: a1, mida: a1 - a0 });
    }
    if (forats.length >= f) {
      dreceres = forats.sort(function (x, y) { return y.mida - x.mida; }).slice(0, f);
      break;
    }
  }

  var cos = [];
  triats.forEach(function (c, i) {
    cos.push({ ini: c.t, fi: c.t + len, p: wp });
    var dr = dreceres.filter(function (x) { return x.i === i; })[0];
    if (dr) {
      /* la drecera: el tros del mig del forat, a com a molt ×12 */
      var out = wp * P, falta = (dr.a1 - dr.a0) * 0.7, cap = out * 12;
      var tros = Math.min(falta, cap), mig = (dr.a0 + dr.a1) / 2;
      cos.push({ ini: mig - tros / 2, fi: mig + tros / 2, p: wp });
    }
  });
  if (sobra > 0 && cos.length) {
    var ult = cos[cos.length - 1];
    var vel2 = (ult.fi - ult.ini) / (ult.p * P);
    ult.p += sobra;
    if (Math.abs(vel2 - 1) < 0.02) ult.fi = Math.min(D - 0.02, ult.ini + ult.p * P);
    if (ult.fi - ult.ini < ult.p * P - 0.01 && Math.abs(vel2 - 1) < 0.02) {
      /* no hi cap: tirar l'inici enrere */
      ult.ini = Math.max(0, ult.fi - ult.p * P);
    }
  }
  segs = segs.concat(cos);
  return tanca(A, segs, P);
}

function tanca(A, segs, P) {
  var T = 0;
  segs.forEach(function (s) {
    s.out = s.p * P;
    /* a velocitat real, el tros ha de durar exactament el que ocupa */
    var vel = (s.fi - s.ini) / s.out;
    if (vel < 1) {
      s.fi = Math.min(A.durada, s.ini + s.out);
      if (s.fi - s.ini < s.out) s.ini = Math.max(0, s.fi - s.out);
    }
    s.cx = centreDe(A, s.ini, s.fi);
    s.ini = Math.round(s.ini * 1000) / 1000;
    s.fi = Math.round(s.fi * 1000) / 1000;
    T += s.out;
  });
  return { P: P, T: T, segments: segs };
}

export function velocitat(s) { return (s.fi - s.ini) / s.out; }
export function esReal(s) { return Math.abs(velocitat(s) - 1) < 0.03; }

/* ================================================================
   Muntar el Reel
   ================================================================ */
function retall(W, H, cx) {
  if (W / H > RATIO) {
    var cw = Math.round(H * RATIO);
    var left = clamp(Math.round(cx * W - cw / 2), 0, W - cw);
    return { left: left, top: 0, width: cw, height: H };
  }
  var ch = Math.round(W / RATIO);
  return { left: 0, top: Math.max(0, Math.round((H - ch) / 2)), width: W, height: Math.min(H, ch) };
}

function parteix(ctx, text, ample) {
  var paraules = String(text).split(/\s+/).filter(Boolean), linies = [], l = "";
  paraules.forEach(function (p) {
    var prova = l ? l + " " + p : p;
    if (ctx.measureText(prova).width > ample && l) { linies.push(l); l = p; }
    else l = prova;
  });
  if (l) linies.push(l);
  return linies;
}

function pintaText(ctx, text, alfa) {
  if (!text || alfa <= 0) return;
  ctx.save();
  ctx.globalAlpha = alfa;
  var mida = text.length > 34 ? 62 : text.length > 22 ? 70 : 80;
  ctx.font = "700 " + mida + "px Archivo, 'Helvetica Neue', Arial, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  var linies = parteix(ctx, text, 900).slice(0, 4);
  var y = 300;
  ctx.lineJoin = "round";
  ctx.lineWidth = Math.round(mida * 0.17);
  ctx.strokeStyle = "rgba(0,0,0,0.82)";
  ctx.fillStyle = "#ffffff";
  linies.forEach(function (l) {
    ctx.strokeText(l, AMPLE / 2, y);
    ctx.fillText(l, AMPLE / 2, y);
    y += Math.round(mida * 1.14);
  });
  ctx.restore();
}

/* Un tros de l'àudio original, enganxat en un sol AudioBuffer */
async function trosAudio(asink, ini, fi, ctx) {
  var out = null, sr = 0, nc = 0;
  for await (var w of asink.buffers(ini, fi)) {
    var b = w.buffer;
    if (!out) {
      sr = b.sampleRate; nc = Math.min(2, b.numberOfChannels);
      out = ctx.createBuffer(nc, Math.max(1, Math.ceil((fi - ini) * sr)), sr);
    }
    var off = Math.round((w.timestamp - ini) * sr);
    for (var c = 0; c < nc; c++) {
      var src = b.getChannelData(Math.min(c, b.numberOfChannels - 1)), dst = out.getChannelData(c);
      var i0 = Math.max(0, -off), i1 = Math.min(src.length, dst.length - off);
      if (i1 > i0) dst.set(src.subarray(i0, i1), off + i0);
    }
  }
  return out;
}

async function mescla(c, r, pistaBuf, T) {
  var sr = 48000;
  var oac = new OfflineAudioContext(2, Math.ceil(T * sr), sr);
  if (pistaBuf) {
    var s = oac.createBufferSource();
    s.buffer = pistaBuf;
    var g = oac.createGain();
    s.connect(g); g.connect(oac.destination);
    g.gain.setValueAtTime(0, 0);
    g.gain.linearRampToValueAtTime(1, 0.02);
    g.gain.setValueAtTime(1, Math.max(0.03, T - 0.7));
    g.gain.linearRampToValueAtTime(0, T);
    s.start(0, Math.max(0, r.pistaInici || 0), T);
  }
  /* el so del clip: baix sota la pista, i només on va a velocitat real.
     Accelerat sonaria a ratolí. Sense pista, a volum sencer. */
  var vol = pistaBuf ? clamp(+r.volum || 0, 0, 1) : 1;
  if (c.at && vol > 0) {
    var asink = new MB.AudioBufferSink(c.at);
    var tout = 0;
    for (var sg of r.segments) {
      if (esReal(sg)) {
        var buf = await trosAudio(asink, sg.ini, sg.fi, oac);
        if (buf) {
          var n = oac.createBufferSource();
          n.buffer = buf;
          var gg = oac.createGain();
          n.connect(gg); gg.connect(oac.destination);
          var d = Math.min(sg.out, buf.duration);
          gg.gain.setValueAtTime(0, tout);
          gg.gain.linearRampToValueAtTime(vol, tout + 0.012);
          gg.gain.setValueAtTime(vol, Math.max(tout + 0.013, tout + d - 0.012));
          gg.gain.linearRampToValueAtTime(0, tout + d);
          n.start(tout, 0, d);
        }
      }
      tout += sg.out;
    }
  }
  return await oac.startRendering();
}

/*
  o = { file, recepta, pistaBuf (AudioBuffer o null), codecAudio, desti (WritableStream o null),
        onProgres, atura }
  Torna un Blob si no hi ha desti.
*/
export async function munta(o) {
  var r = o.recepta, avisa = o.onProgres || function () {}, atura = o.atura || function () { return false; };
  var c = await obre(o.file);
  var sortida = null;
  try {
    var T = r.segments.reduce(function (s, x) { return s + x.out; }, 0);
    var t = tela(AMPLE, ALT), ctx = t.getContext("2d");
    ctx.fillStyle = "#000"; ctx.fillRect(0, 0, AMPLE, ALT);
    if (r.text) { try { await document.fonts.load("700 80px Archivo"); } catch (e) {} }

    var vsrc = new MB.CanvasSource(t, { codec: "avc", quality: MB.QUALITY_HIGH, keyFrameInterval: 1 });
    sortida = new MB.Output({
      format: new MB.Mp4OutputFormat({ fastStart: "in-memory" }),
      target: o.desti ? new MB.StreamTarget(o.desti, { chunked: true }) : new MB.BufferTarget()
    });
    sortida.addVideoTrack(vsrc, { frameRate: FPS });
    var asrc = null;
    var hiHaSo = !!o.pistaBuf || !!c.at;
    if (hiHaSo && o.codecAudio) {
      asrc = new MB.AudioBufferSource({ codec: o.codecAudio, quality: MB.QUALITY_HIGH });
      sortida.addAudioTrack(asrc);
    }
    await sortida.start();

    if (asrc) {
      avisa(0.02, "Mesclant el so");
      var so = await mescla(c, r, o.pistaBuf, T);
      await asrc.add(so);
      asrc.close();
    }

    /* el text de dalt: el ganxo i un segon i mig més, i s'esvaeix */
    var hook = r.segments[0] && r.segments[0].ganxo ? r.segments[0].out : 0;
    var textFins = Math.min(T, Math.max(3.0, hook + 1.5));
    var total = Math.round(T * FPS), fet = 0;
    var tout = 0;
    var petita = tela(27, 48), pctx = petita.getContext("2d");

    for (var sg of r.segments) {
      var f0 = Math.round(tout * FPS), f1 = Math.round((tout + sg.out) * FPS);
      var vel = velocitat(sg);
      var temps = [];
      for (var f = f0; f < f1; f++) temps.push(Math.min(sg.fi - 0.001, sg.ini + ((f - f0) / FPS) * vel));
      var encaixa = r.enquadrament === "encaixa" && c.W / c.H > RATIO * 1.05;
      var sink = encaixa
        ? new MB.CanvasSink(c.vt, { width: AMPLE, poolSize: 2 })
        : new MB.CanvasSink(c.vt, { crop: retall(c.W, c.H, sg.cx == null ? 0.5 : sg.cx), width: AMPLE, height: ALT, fit: "fill", poolSize: 2 });
      var k = 0;
      for await (var w of sink.canvasesAtTimestamps(temps)) {
        if (atura()) throw new Error("Aturat");
        var fr = f0 + k++;
        if (w) {
          if (encaixa) {
            var cv = w.canvas, h = Math.round(AMPLE * cv.height / cv.width);
            /* fons: el mateix fotograma, petit i ampliat, que queda borrós */
            pctx.drawImage(cv, 0, 0, 27, 48);
            ctx.imageSmoothingEnabled = true;
            ctx.imageSmoothingQuality = "high";
            ctx.drawImage(petita, 0, 0, AMPLE, ALT);
            ctx.fillStyle = "rgba(0,0,0,0.35)"; ctx.fillRect(0, 0, AMPLE, ALT);
            ctx.drawImage(cv, 0, Math.round((ALT - h) / 2), AMPLE, h);
          } else {
            ctx.drawImage(w.canvas, 0, 0, AMPLE, ALT);
          }
        }
        var tt = fr / FPS;
        if (r.text && tt < textFins) pintaText(ctx, r.text, clamp((textFins - tt) / 0.25, 0, 1));
        await vsrc.add(tt, 1 / FPS);
        fet++;
        if (fet % 6 === 0) avisa(0.05 + 0.93 * fet / total, "Muntant");
      }
      tout += sg.out;
    }
    vsrc.close();
    avisa(0.99, "Tancant el fitxer");
    await sortida.finalize();
    if (!o.desti) return new Blob([sortida.target.buffer], { type: "video/mp4" });
    return null;
  } catch (e) {
    if (sortida && sortida.state !== "finalized" && sortida.state !== "canceled") {
      try { await sortida.cancel(); } catch (e2) {}
    }
    throw e;
  } finally {
    c.input.dispose();
  }
}

/* Llegir un MP4 acabat (per a les proves i per comprovar la sortida) */
export async function fitxa(blob) {
  var input = new MB.Input({ formats: MB.ALL_FORMATS, source: new MB.BlobSource(blob) });
  try {
    var vt = await input.getPrimaryVideoTrack(), at = await input.getPrimaryAudioTrack();
    return {
      durada: await input.computeDuration(),
      W: vt ? await vt.getDisplayWidth() : 0,
      H: vt ? await vt.getDisplayHeight() : 0,
      video: vt ? await vt.getCodec() : null,
      audio: at ? await at.getCodec() : null
    };
  } finally { input.dispose(); }
}

/* ================================================================
   Claude: mira els fotogrames i proposa el ganxo, els moments i el text
   ================================================================ */
var EINA = {
  name: "proposta",
  description: "La proposta de muntatge per a aquest clip.",
  input_schema: {
    type: "object",
    properties: {
      tipus: { type: "string", enum: ["timelapse", "postprocessat", "peca", "collab"],
               description: "timelapse d'impressió, postprocessat (llimar, pintar, muntar), peca (peça acabada: reveal i detalls) o collab (unboxing o col·laboració amb una marca)." },
      ganxo: { type: "object", properties: { segon: { type: "number" }, motiu: { type: "string" } }, required: ["segon"],
               description: "El segon del clip amb què ha d'obrir el Reel." },
      moments: { type: "array", maxItems: 8,
                 items: { type: "object", properties: { segon: { type: "number" }, pes: { type: "number" }, nota: { type: "string" } }, required: ["segon", "pes"] },
                 description: "Moments que valen la pena, amb pes de 0 a 1." },
      text_pantalla: { type: "string", description: "Text curt sobre el vídeo, màxim 7 paraules." },
      titol: { type: "string", description: "Primera línia del copy, com a molt 90 caràcters. També serà el títol del Short." },
      cos: { type: "string", description: "La resta del copy: una a tres frases curtes, sense hashtags." },
      hashtags: { type: "array", maxItems: 12, items: { type: "string" } },
      requisits: { type: "array",
                   items: { type: "object", properties: { id: { type: "string" }, estat: { type: "string", enum: ["si", "no", "no_se"] }, nota: { type: "string" } }, required: ["id", "estat"] } }
    },
    required: ["tipus", "ganxo", "moments", "text_pantalla", "titol", "cos", "hashtags"]
  }
};

var SISTEMA =
  "Ets l'editor de vídeo de Zenkai3D Studio, un estudi que imprimeix figures i peces en 3D i les publica en Reels d'Instagram, TikTok i YouTube Shorts.\n" +
  "Reps fotogrames d'un clip en brut, cadascun amb el segon on és. Un programa muntarà el Reel amb el que diguis: obrirà amb el ganxo i farà servir els moments que marquis.\n" +
  "El ganxo és el que fa aturar el dit al primer segon: normalment la peça acabada, el color final o el moment més vistós. En un timelapse, la impressió acabada.\n" +
  "Dona pes baix als fotogrames moguts, foscos, desenfocats o on no passa res. Si hi ha mans treballant (llimar, pintar, muntar), aquells moments valen.\n" +
  "El text de pantalla ha de ser curt i concret, sense clickbait. El copy, natural, com qui ho explica a un amic que també imprimeix. Com a molt dos emojis. " +
  "No t'inventis dades que no es vegin o que no et donin: materials, hores d'impressió, marques, mides.\n" +
  "Si et passen requisits d'una marca, digues per a cadascun si es compleix en el que veus (si, no o no_se) i posa al copy els hashtags i mencions que demanen.";

function introClaude(A, ctx) {
  var l = [];
  l.push("Clip: " + (ctx.nom || "") + " · " + A.durada.toFixed(1) + " s · " + A.W + "×" + A.H + (A.teSo ? " · amb so" : " · sense so"));
  if (ctx.tipus) l.push("Tipus (ja decidit per la carpeta): " + ctx.tipus + ".");
  else l.push("El tipus no se sap: decideix-lo tu.");
  l.push("El Reel durarà uns " + Math.round(ctx.objectiu || 15) + " s.");
  if (ctx.idioma) l.push(ctx.idioma);
  if (ctx.exemples && ctx.exemples.length) {
    l.push("Copys de reels recents del compte, per al to i la llengua:");
    ctx.exemples.forEach(function (e) { l.push("- " + e); });
  }
  if (ctx.collab) {
    l.push("Col·laboració amb " + ctx.collab.marca + ".");
    if (ctx.collab.requisits && ctx.collab.requisits.length) {
      l.push("Requisits pendents (id: text):");
      ctx.collab.requisits.forEach(function (q) { l.push("- " + q.id + ": " + q.text); });
    }
    if (ctx.collab.etiquetes && ctx.collab.etiquetes.length) l.push("Hashtags i mencions obligatoris: " + ctx.collab.etiquetes.join(" "));
    if (ctx.collab.notes) l.push("Notes de la col·laboració: " + String(ctx.collab.notes).slice(0, 600));
  }
  /* on hi ha activitat, perquè Claude sàpiga què passa entre fotogrames */
  var M = A.mostres, trams = [], n = 6, pas = A.durada / n;
  for (var i = 0; i < n; i++) {
    var dins = M.filter(function (m) { return m.t >= i * pas && m.t < (i + 1) * pas; });
    var mv = dins.reduce(function (s, m) { return s + m.mov; }, 0) / Math.max(1, dins.length);
    trams.push(Math.round(i * pas) + "-" + Math.round((i + 1) * pas) + " s: moviment " + mv.toFixed(1));
  }
  l.push("Moviment per trams (0 = quiet): " + trams.join("; ") + ".");
  l.push("Ara els fotogrames:");
  return l.join("\n");
}

export async function demanaClaude(o) {
  var A = o.analisi, content = [{ type: "text", text: introClaude(A, o.context || {}) }];
  A.fotos.forEach(function (f) {
    content.push({ type: "text", text: "Segon " + f.t.toFixed(1) });
    content.push({ type: "image", source: { type: "base64", media_type: "image/jpeg", data: f.url.split(",")[1] } });
  });
  var cos = {
    model: o.model || "claude-sonnet-5-5",
    max_tokens: 1800,
    system: SISTEMA,
    tools: [EINA],
    tool_choice: { type: "tool", name: "proposta" },
    messages: [{ role: "user", content: content }]
  };
  var r = await fetch(o.url, {
    method: "POST",
    headers: { "content-type": "application/json", authorization: "Bearer " + (o.token || "") },
    body: JSON.stringify(cos)
  });
  if (!r.ok) {
    var msg = "";
    try { var j = await r.json(); msg = (j.error && (j.error.message || j.error)) || ""; } catch (e) {}
    var err = new Error("Claude no ha respost (" + r.status + (msg ? ": " + msg : "") + ").");
    err.status = r.status;
    throw err;
  }
  var res = await r.json();
  var us = (res.content || []).filter(function (b) { return b.type === "tool_use"; })[0];
  if (!us) throw new Error("Claude no ha tornat cap proposta.");
  return us.input;
}
