// Wake filter for a Meet call: node meet_filtro.mjs reads reader lines on stdin and prints only the ones worth waking Claude for.
// Env MEET_GAP_S 90 (non-urgent spacing), MEET_NAMES bernard,bernie, MEET_CTX 3 (previous turns appended to a wake); control lines always pass.
// Prompter mode (default in the CLI): MEET_PUENTES=0 turns it off INCLUDING the hold; MEET_HOLD_MS 4000 / MEET_MAXHOLD_MS 12000 (wait for the speaker to pause), --hoja <file> with `STANDUP: <script>`.
// Who counts as "someone else" and extra topic words are configuration, never code: MEET_OTROS / MEET_TEMAS or the untracked escucha/meet_config.local.json (MEET_CONFIG overrides the path).
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";
import { writeFileSync, rmSync, readFileSync, existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const CONTROL = /^(BACKLOG|FIN|MURIO|⚠|↻|captions|Captions de Meet|#)/;
export const TRIGGERS = /pilot|\bGA\b|general availability|deploy|promot|merged|approv|email code|sign-?in|one-time|\bOTP\b|retrieval|quality|\bP0\b|incident|outage|commit|deadline|\bETA\b|by (monday|tuesday|wednesday|thursday|friday|tomorrow|end of)|can you|could you|will you|would you|are you able|who (owns|will|is)|\bowner\b|assign|tech lead|your (ticket|pr|part)/i;
// A proposal, a request for a commitment or a decision, said as a statement.
export const PROPUESTA = /personally think|from my perspective|\b(i|we) (think|believe|feel|guess)\b.*\b(could|should|can|need|have to)\b|\bwe (could|should|can) (just |also |maybe )?\w+|\blet'?s \w+|why don'?t we|what if we|i'?m not sure (that )?we need|turn (it|that|this|\w+) on|allow (it|that|this)|enable (it|that|this)|roll(ing)? (it |this |that )?out|i need you|we need you|need you to|\b(can|could|should) we\b|i'?d (like|want|prefer)|i want (you|us)|go ahead and|sign(ed)? off/i;
const RESPALDO = /^(okay|ok|yep|yeah|yes|no|right|all right|alright|exactly|awesome|great|cool|sure|got it|thank you|thanks|perfect|nice|sounds good|that'?s okay|that'?s fine|no worries|mm+|uh+|um+)\b/i;
const FORMA_PREGUNTA = /^(?:(?:and|so|but|um|uh|okay|ok|well|now|then|like),?\s+)*(what|when|where|who|whom|whose|why|how|which|is|are|was|were|do|does|did|can|could|would|will|should|shall|have|has|any|anyone|anybody|anything)\b/i;
const A_TODOS = /\b(anyone|anybody|everyone|everybody|any (questions|thoughts|objections|concerns)|who (owns|wants|can|will|is))\b/i;
const CIERRE_PROPIO = /that('?s| is| would be| will be) (it|all|everything)|you'?re welcome|back to you|i'?m done/i;
const LINE = /^CACHO (\d+) \[([^\]]*?) · ([^\]]*)\]: (.*?)( →TI)?$/;
const TURNO_RE = /\bthank(s| you)\b.*\bbernard\b|\bbernard\b.{0,24}\b(you'?re up|go ahead|go next|your turn|get us started|want to|would you like to|ready|can you (start|go|give))|\b(next|up next|over to)\b.{0,15}\bbernard\b|(?:^|[,.?!]\s*)bernard[.?!]?\s*$/i;
// Closing lines that mean "I finished my turn" for anticipating the next speaker; "you're welcome" and "back to you" are not that.
const CIERRE_AJENO = /that('?s| is| would be| will be) (it|all|everything)|i'?m done/i;
const ACLARA_RE = /\b(we (never|don'?t|can'?t|haven'?t)|never (have|had|talked|established)|not (even )?(a thing|something|how|the way|true|correct)|that'?s not|that is not|isn'?t (a thing|how|true)|nothing to wait|not holding|not blocking|not blocked|there is no|there'?s no|no such)\b/i;
// Fixed lines the script itself supplies: safe, no facts, no commitment beyond a follow-up.
export const PUENTES = {
  PREGUNTA: "Let me double-check that.",
  CONFUSO: "Could you clarify that?",
  ACLARA: "Understood, thanks for clarifying.",
  RESPUESTA: "Thanks, understood.",
  PROPUESTA: "That makes sense. Let me think about it and follow up on Slack.",
  TURNO: "Hello. Let me pull up my notes.",
};
const palabras = (t) => t.trim().split(/\s+/).filter(Boolean).length;

export class Filtro {
  constructor({ gapMs = 90000, nombres = ["bernard", "bernie"], otros = [], temas = [], pisoMs = 30000, repiteMs = 20000, contexto = 0, puentes = false, holdMs = 0, maxHoldMs = 12000, hoja = null } = {}) {
    this.triggers = temas.length ? new RegExp(`${TRIGGERS.source}|${temas.join("|")}`, "i") : TRIGGERS;
    Object.assign(this, { gapMs, nombres, otros, pisoMs, repiteMs, contexto, puentes, holdMs, maxHoldMs, hoja });
    this.ultimoNoUrgente = -Infinity; this.omitidos = 0; this.ultimoYou = -Infinity;
    this.dichoYou = []; this.invitado = null; this.urgentePor = new Map(); this.hablaCon = new Map();
    this.racha = { quien: null, n: 0 }; this.anterior = null; this.hist = [];
    this.retenido = null; this.totalYou = 0; this.dichoUltimo = []; this.ultimoAnticipo = -Infinity; this.cierreAjeno = -Infinity;
  }
  // Bernard holds the floor: he said a real turn recently and has not closed it.
  piso(now) {
    this.dichoYou = this.dichoYou.filter((x) => now - x.t < 120000);
    return now - this.ultimoYou < this.pisoMs && this.dichoYou.reduce((a, x) => a + x.n, 0) >= 20;
  }
  recordar(quien, texto) { this.hist.push(`${quien.split(" ")[0]}: ${texto.slice(0, 160)}`); if (this.hist.length > 6) this.hist.shift(); }
  guion() {
    if (typeof this.hoja === "function") return this.hoja();
    if (!this.hoja) return "";
    try { return (/^STANDUP:\s*(.+)$/m.exec(readFileSync(this.hoja, "utf8")) || [])[1]?.trim() || ""; } catch { return ""; }
  }
  // Fixed-table suffix for a wake that asks Bernard to speak: the line exists before Claude thinks.
  sufijo(salida, texto) {
    if (!/→TI/.test(salida)) return "";
    const g = this.guion();
    const clase = /\[TURNO\]|\[ANTICIPO\]/.test(salida) ? "TURNO" : /\[ACLARA\]/.test(salida) ? "ACLARA" : /\[PROPUESTA\]/.test(salida) ? "PROPUESTA"
      : /\[RESPUESTA\]/.test(salida) ? "RESPUESTA" : palabras(texto) < 4 || !/[?]$/.test(texto.trim()) && !FORMA_PREGUNTA.test(texto.trim()) ? "CONFUSO" : "PREGUNTA";
    const dijo = this.dichoUltimo.length ? ` ‖ dijiste: ${this.dichoUltimo.slice(-2).join(" | ")}` : "";
    if (clase === "TURNO" && g) return ` ‖ guion (sin verificar): ${g}${dijo}`;
    return ` ‖ puente: ${PUENTES[clase]}${dijo}`;
  }
  // A held RESPUESTA/PROPUESTA leaves when its speaker pauses (or after maxHoldMs of talking); anyone else speaking first makes it stale.
  tick(now) {
    const r = this.retenido;
    if (!r || (now - r.ultimo < this.holdMs && now - r.desde < this.maxHoldMs)) return null;
    this.retenido = null;
    const antes = this.hist.slice(-this.contexto);
    return this.armar(r.linea, r.salida, r.texto, antes);
  }
  armar(linea, salida, texto, antes) {
    const ctx = this.contexto && antes.length ? ` ‖ antes: ${antes.join(" | ")}` : "";
    return `${linea.replace(/ →TI$/, "")}${salida}${ctx}${this.puentes ? this.sufijo(salida, texto) : ""}`;
  }
  // Returns the line to print (or null for silence) for one reader line at time `now`.
  paso(linea, now) {
    if (CONTROL.test(linea)) { if (/^(FIN|MURIO)/.test(linea)) this.retenido = null; return linea; }
    const m = LINE.exec(linea);
    if (!m) return null;
    const [, , , quien, texto, aTi] = m;
    const r = this.retenido;
    if (r && (quien === "You" || quien !== r.quien)) this.retenido = null;
    else if (r) r.ultimo = now;
    const antes = this.hist.slice(-this.contexto);
    const salida = this.decidir(quien, texto, Boolean(aTi), now);
    this.recordar(quien, texto);
    if (!salida) return null;
    if (this.holdMs > 0 && /→TI \[(RESPUESTA|PROPUESTA|ACLARA)\]/.test(salida)) {
      this.retenido = { quien, linea, salida, texto, desde: this.retenido?.desde ?? now, ultimo: now };
      return null;
    }
    return this.armar(linea, salida, texto, antes);
  }
  decidir(quien, texto, pregunta, now) {
    const bajo = texto.toLowerCase();
    const primer = quien.toLowerCase().split(" ")[0];
    if (quien === "You") {
      this.ultimoYou = now; this.dichoYou.push({ t: now, n: palabras(texto) }); this.totalYou += palabras(texto);
      if (palabras(texto) >= 5) { this.dichoUltimo.push(texto.slice(0, 140)); if (this.dichoUltimo.length > 4) this.dichoUltimo.shift(); }
      if (CIERRE_PROPIO.test(texto)) { this.dichoYou = []; this.invitado = null; }
      else { const a = this.otros.find((x) => new RegExp("\\b" + x + "\\b").test(bajo)); if (a) this.invitado = { nombre: a, hasta: now + 60000 }; }
      this.racha = { quien, n: 1 };
      return null;
    }
    const previo = this.anterior;
    this.racha = this.racha.quien === quien ? { quien, n: this.racha.n + 1 } : { quien, n: 1 };
    if (!previo || previo.quien !== quien) this.anterior = { quien, t: now, antesDe: previo };
    else this.anterior.t = now;
    const hablando = now - this.ultimoYou < 6000 ? " [BERNARD-HABLANDO]" : "";
    const urgente = (marca) => {
      if (now - (this.urgentePor.get(primer) ?? -Infinity) < this.repiteMs) return null;
      this.urgentePor.set(primer, now);
      return ` →TI${marca}${hablando}`;
    };
    if (CIERRE_AJENO.test(texto)) this.cierreAjeno = now;
    // The previous presenter wrapped up and Bernard has not delivered yet: the script is shown once, before anyone names him.
    if (this.puentes && this.guion() && CIERRE_AJENO.test(texto) && this.totalYou < 25 && now - this.ultimoAnticipo > 120000) {
      this.ultimoAnticipo = now; return " →TI [ANTICIPO]";
    }
    if (this.nombres.some((x) => x && bajo.includes(x))) {
      this.urgentePor.set(primer, now);
      const turno = this.puentes && (TURNO_RE.test(texto) || now - this.cierreAjeno < 20000) && this.totalYou < 25;
      return ` →TI${turno ? " [TURNO]" : ""}${hablando}`;
    }
    const n = palabras(texto);
    const nombraOtro = this.otros.some((x) => x !== primer && new RegExp("\\b" + x + "\\b").test(bajo));
    if (nombraOtro) this.hablaCon.set(primer, now);
    if (n <= 3 || (RESPALDO.test(texto.trim()) && n <= 9)) return null;
    const propone = PROPUESTA.test(texto);
    const invitado = this.invitado && now < this.invitado.hasta && this.invitado.nombre === primer;
    if (!nombraOtro && (invitado || this.piso(now)) && (n >= 5 || pregunta)) return urgente(propone ? " [PROPUESTA]" : this.puentes && ACLARA_RE.test(texto) ? " [ACLARA]" : " [RESPUESTA]");
    if (propone && this.triggers.test(texto)) return urgente(" [PROPUESTA]");
    if (pregunta && !nombraOtro && this.preguntaAbierta(quien, primer, texto, bajo, now)) return urgente("");
    if (!this.triggers.test(texto)) return null;
    if (now - this.ultimoNoUrgente < this.gapMs) { this.omitidos++; return null; }
    this.ultimoNoUrgente = now;
    const extra = this.omitidos ? ` (+${this.omitidos} frases omitidas por ritmo; léelas con tail)` : "";
    this.omitidos = 0;
    return ` [TEMA]${hablando}${extra}`;
  }
  // A "?" is a real open question only if it has question form and is not aimed at whoever that speaker is talking with.
  preguntaAbierta(quien, primer, texto, bajo, now) {
    if (A_TODOS.test(texto) && (this.racha.n < 3 || /\bany (questions|thoughts|objections|concerns)\b/i.test(texto))) return true;
    if (!FORMA_PREGUNTA.test(texto.trim())) return false;
    if (now - (this.hablaCon.get(primer) ?? -Infinity) < 120000) return false;
    if (this.racha.n >= 3 && !/\byou(r)?\b/.test(bajo)) return false;
    const otro = this.anterior?.antesDe;
    if (otro && otro.quien !== "You" && now - otro.t < 60000) return false;
    return true;
  }
}

const AQUI = dirname(fileURLToPath(import.meta.url));
const lista = (s) => String(s).split(",").map((x) => x.trim().toLowerCase()).filter(Boolean);

// Options from env + the untracked local config; `puentes` off also forces the hold off (one switch, plain behavior).
export function desdeEntorno(env = process.env, argv = [], archivo = env.MEET_CONFIG || join(AQUI, "meet_config.local.json")) {
  let cfg = {};
  try { if (existsSync(archivo)) cfg = JSON.parse(readFileSync(archivo, "utf8")); } catch { /* sin config local: sólo nombres propios */ }
  const puentes = env.MEET_PUENTES !== "0";
  return {
    gapMs: Number(env.MEET_GAP_S || 90) * 1000, contexto: Number(env.MEET_CTX ?? 3), nombres: lista(env.MEET_NAMES || "bernard,bernie"),
    otros: env.MEET_OTROS ? lista(env.MEET_OTROS) : lista(cfg.otros ?? []),
    temas: env.MEET_TEMAS ? env.MEET_TEMAS.split("|").filter(Boolean) : (cfg.temas ?? []),
    puentes, holdMs: puentes ? Number(env.MEET_HOLD_MS ?? 4000) : 0, maxHoldMs: Number(env.MEET_MAXHOLD_MS ?? 12000),
    hoja: argv.includes("--hoja") ? argv[argv.indexOf("--hoja") + 1] : env.MEET_HOJA || null,
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const f = new Filtro(desdeEntorno(process.env, process.argv));
  const PIDF = process.argv.includes("--pid-file") ? process.argv[process.argv.indexOf("--pid-file") + 1] : null;
  if (PIDF) { try { writeFileSync(PIDF, String(process.pid)); } catch { /* opcional */ } process.on("exit", () => { try { rmSync(PIDF); } catch { /* ya no existe */ } }); }
  setInterval(() => { const o = f.tick(Date.now()); if (o) console.log(o); }, 250).unref();
  createInterface({ input: process.stdin }).on("line", (l) => { const o = f.paso(l, Date.now()); if (o) console.log(o); if (/^(FIN|MURIO)/.test(l)) setTimeout(() => process.exit(0), 500); }).on("close", () => process.exit(0));
}
