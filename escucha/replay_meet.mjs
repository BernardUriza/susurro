// node replay.mjs <filtro.mjs> <transcripcion.txt> [--v2] [--hoja file] [--json]
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
const [mod, file, ...rest] = process.argv.slice(2);
const v2 = rest.includes("--v2");
const hoja = rest.includes("--hoja") ? rest[rest.indexOf("--hoja") + 1] : null;
const { Filtro, desdeEntorno } = await import(pathToFileURL(mod).href);
const { otros, temas } = desdeEntorno({}, []);
const opts = { contexto: 3, otros, temas };
if (v2) Object.assign(opts, { puentes: true, holdMs: 4000, maxHoldMs: 12000, hoja });
const f = new Filtro(opts);
const L = readFileSync(file, "utf8").split(/\r?\n/).filter((l) => l.startsWith("CACHO"));
const W = (t) => t.trim().split(/\s+/).length;
let t = 0, prevQ = null; const ev = []; const lines = [];
const RE = /^CACHO (\d+) \[[^\]]*? · ([^\]]*)\]: (.*?)( →TI)?$/;
for (const l of L) {
  const m = RE.exec(l); if (!m) continue;
  const [, n, q, txt] = m;
  t += W(txt) * 350 + 400 + (prevQ && prevQ !== q ? 600 : 0); prevQ = q;
  // tick the clock up to this line
  for (let c = lines.length ? lines[lines.length - 1].t : 0; c < t; c += 250) { const o = (f.tick ? f.tick(c) : null); if (o) ev.push({ t: c, o, kind: "tick" }); }
  lines.push({ n: +n, q, t, txt });
  const o = f.paso(l, t); if (o) ev.push({ t, n: +n, o, kind: "line" });
}
for (let c = t; c < t + 12000; c += 250) { const o = (f.tick ? f.tick(c) : null); if (o) ev.push({ t: c, o, kind: "tick" }); }
const byN = new Map(lines.map((x) => [x.n, x]));
const wakes = ev.filter((e) => /→TI/.test(e.o));
const you = lines.filter((x) => x.q === "You");
// a "Bernard turn" = run of You lines with gaps < 20 s
const turns = []; for (const y of you) { const last = turns[turns.length - 1]; if (last && y.t - last.end < 20000) last.end = y.t; else turns.push({ start: y.t, end: y.t, n: y.n }); }
const hit = (e) => you.some((y) => y.t > e.t && y.t - e.t <= 30000);
const covered = turns.filter((tn) => wakes.some((e) => e.t <= tn.start && tn.start - e.t <= 30000)).length;
const midSpeech = wakes.filter((e) => { const k = lines.find((x) => x.t > e.t - 1 && x.t > e.t && true); const cur = [...lines].reverse().find((x) => x.t <= e.t); const nxt = lines.find((x) => x.t > e.t); return cur && nxt && cur.q === nxt.q && cur.q !== "You" && nxt.t - e.t < 3000; }).length;
const cls = {}; for (const e of wakes) { const k = (/\[(\w+)\]/.exec(e.o) || [, "NOMBRE/PREGUNTA"])[1]; cls[k] = (cls[k] || 0) + 1; }
const out = { file: file.split(/[\\/]/).slice(-2)[0], cachos: lines.length, minutosSinteticos: +(t / 60000).toFixed(1), eventos: ev.length, wakesTI: wakes.length, porClase: cls, wakesSeguidosDeBernard30s: wakes.filter(hit).length, wakesSinRespuestaDeBernard: wakes.filter((e) => !hit(e)).length, turnosDeBernard: turns.length, turnosCubiertos: covered, wakesAMitadDeFrase: midSpeech };
console.log(JSON.stringify(out));
if (rest.includes("--eventos")) for (const e of ev) console.log(`  t=${(e.t / 1000).toFixed(1)}s ${e.kind} ${e.o.slice(0, 330)}`);
