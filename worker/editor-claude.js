/* ------------------------------------------------------------------
   editor-claude.js — Worker de Cloudflare per a l'editor de clips.

   L'editor és una pàgina pública a GitHub Pages: la clau de l'API de
   Claude no hi pot anar. Viu aquí, com a secret del Worker, i el Worker
   només deixa passar qui porta una sessió de Google de l'estudi.

   Com es posa en marxa (un sol cop):
     1. dash.cloudflare.com › Workers & Pages › Create › Worker.
     2. Edit code: enganxa aquest fitxer sencer i Deploy.
     3. Settings › Variables and Secrets › Add:
          ANTHROPIC_API_KEY  (Secret)  la clau de console.anthropic.com
        I, si cal canviar-los:
          COMPTE   (Text)  zenkai3dstudio@gmail.com
          MODEL    (Text)  claude-sonnet-5-5
     4. Copia l'adreça del Worker (https://….workers.dev) a l'editor,
        a Carpetes › Claude.
   ------------------------------------------------------------------ */

const ORIGENS = ["https://zenkai3dstudio.github.io", "https://roninsilent.github.io"];
const LOCAL = /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/;
const COMPTE_PER_DEFECTE = "zenkai3dstudio@gmail.com";
const MODEL_PER_DEFECTE = "claude-sonnet-5-5";
const MAX_TOKENS = 4000;

/* sessions de Google ja comprovades, perquè cada clip no torni a preguntar */
const comprovats = new Map();

export default {
  async fetch(req, env) {
    const origen = req.headers.get("Origin") || "";
    const permes = ORIGENS.includes(origen) || LOCAL.test(origen);
    const cors = {
      "Access-Control-Allow-Origin": permes ? origen : ORIGENS[0],
      "Access-Control-Allow-Headers": "authorization, content-type",
      "Access-Control-Allow-Methods": "POST, OPTIONS",
      "Access-Control-Max-Age": "86400",
      "Vary": "Origin"
    };
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
    if (!permes) return error(403, "Aquest origen no hi té accés.", cors);
    if (req.method !== "POST") return error(405, "Només POST.", cors);
    if (!env.ANTHROPIC_API_KEY) return error(500, "Al Worker li falta el secret ANTHROPIC_API_KEY.", cors);

    const token = (req.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "").trim();
    if (!(await compteOk(token, env))) {
      return error(401, "Cal entrar a l'editor amb el compte de l'estudi.", cors);
    }

    let cos;
    try { cos = await req.json(); } catch (e) { return error(400, "La petició no és JSON.", cors); }
    if (!cos || !Array.isArray(cos.messages)) return error(400, "Falten els missatges.", cors);

    /* el Worker decideix el model i el sostre de tokens, no la pàgina */
    if (!/^claude-[a-z0-9.-]+$/.test(String(cos.model || ""))) cos.model = env.MODEL || MODEL_PER_DEFECTE;
    cos.max_tokens = Math.min(Math.max(1, +cos.max_tokens || 1500), MAX_TOKENS);
    delete cos.stream;

    const r = await fetch("https://api.anthropic.com/v1/messages", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-api-key": env.ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01"
      },
      body: JSON.stringify(cos)
    });
    return new Response(r.body, {
      status: r.status,
      headers: Object.assign({}, cors, { "content-type": "application/json" })
    });
  }
};

async function compteOk(token, env) {
  if (!token) return false;
  const fins = comprovats.get(token);
  if (fins && fins > Date.now()) return true;
  const r = await fetch("https://www.googleapis.com/oauth2/v3/userinfo", {
    headers: { Authorization: "Bearer " + token }
  });
  if (!r.ok) return false;
  const u = await r.json();
  const compte = String(env.COMPTE || COMPTE_PER_DEFECTE).toLowerCase();
  const ok = String(u.email || "").toLowerCase() === compte && u.email_verified !== false;
  if (ok) {
    if (comprovats.size > 200) comprovats.clear();
    comprovats.set(token, Date.now() + 10 * 60 * 1000);
  }
  return ok;
}

function error(status, missatge, cors) {
  return new Response(JSON.stringify({ error: { message: missatge } }), {
    status,
    headers: Object.assign({}, cors, { "content-type": "application/json" })
  });
}
