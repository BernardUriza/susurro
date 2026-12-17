// STOP for a Meet listener: node escucha/meet_parar.mjs <session dir>. Kills only the PIDs the reader and the filter wrote
// (lector.pid, filtro.pid), after checking each one still runs one of our scripts; never by process name.
import { readFileSync, existsSync, rmSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { join } from "node:path";

const SCRIPTS = { "lector.pid": "meet_captions.mjs", "filtro.pid": "meet_filtro.mjs" };
export function lineaDeComandos(pid) {
  try { return execFileSync("powershell.exe", ["-NoProfile", "-Command", `(Get-CimInstance Win32_Process -Filter "ProcessId=${pid}").CommandLine`], { encoding: "utf8" }).trim(); } catch { return ""; }
}
export function parar(dir, { cmd = lineaDeComandos, matar = (p) => process.kill(p) } = {}) {
  const out = [];
  for (const [f, script] of Object.entries(SCRIPTS)) {
    const ruta = join(dir, f);
    if (!existsSync(ruta)) { out.push(`${f}: sin archivo (ya parado)`); continue; }
    const pid = Number(readFileSync(ruta, "utf8").trim());
    if (pid && cmd(pid).includes(script)) { try { matar(pid); out.push(`${f}: PARADO pid=${pid}`); } catch (e) { out.push(`${f}: no pude parar pid=${pid} (${e.message})`); } }
    else out.push(`${f}: pid=${pid} ya no es nuestro proceso; no toco nada`);
    try { rmSync(ruta); } catch { /* ya no existe */ }
  }
  return out;
}
if (process.argv[1] && import.meta.url === new URL(`file:///${process.argv[1].replaceAll("\\", "/")}`).href) {
  const dir = process.argv[2];
  if (!dir) { console.log("uso: node escucha/meet_parar.mjs <carpeta de la sesion>"); process.exit(2); }
  console.log(parar(dir).join("\n"));
}
