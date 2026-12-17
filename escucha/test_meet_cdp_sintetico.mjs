// Synthetic Meet rehearsal (no Chrome, no real call): FAKE_MODE=drop|tabgone|chromedead OUTF=<file> node escucha/test_meet_cdp_sintetico.mjs  -> fake CDP on 9555 + the real reader; add NOSPAWN=1 to launch the reader yourself.
// Synthetic CDP: serves /json/list + a WS that answers Runtime.evaluate with scripted caption snapshots. Own port, no Chrome.
import http from "node:http"; import crypto from "node:crypto"; import { spawn } from "node:child_process"; import { readFileSync, rmSync, existsSync } from "node:fs";
const PORT = 9555; let T0 = Date.now(); const NOSPAWN = !!process.env.NOSPAWN; const pend_ = []; let started = false; const start = () => { if (started) return; started = true; T0 = Date.now(); for (const [ms, f] of pend_) setTimeout(f, ms); }; const mode = process.argv[2] || "full";
let URL_ = "https://meet.google.com/abc-defg-hij"; let gone = false; const FM = process.env.FAKE_MODE || "drop";
let state = { leave: true, blocks: [] }; let sock = null;
const snap = () => JSON.stringify({ url: URL_, leave: state.leave, capBtn: "", blocks: state.blocks });
const srv = http.createServer((req, res) => { res.setHeader("content-type","application/json");
  if (req.url === "/json/list") res.end(gone ? "[]" : JSON.stringify([{ id: "FAKE1", type: "page", url: URL_, webSocketDebuggerUrl: `ws://127.0.0.1:${PORT}/ws` }]));
  else res.end("{}"); });
srv.on("upgrade", (req, s) => { const k = req.headers["sec-websocket-key"];
  s.write("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + crypto.createHash("sha1").update(k + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest("base64") + "\r\n\r\n"); sock = s; if (NOSPAWN) start();
  s.on("data", (b) => { try { let len = b[1] & 127, off = 2; if (len === 126) { len = b.readUInt16BE(2); off = 4; }
    const mask = b.slice(off, off + 4); off += 4; const p = Buffer.alloc(len); for (let i = 0; i < len; i++) p[i] = b[off + i] ^ mask[i % 4];
    const m = JSON.parse(p.toString()); if (m.method !== "Runtime.evaluate") return;
    const out = Buffer.from(JSON.stringify({ id: m.id, result: { result: { value: JSON.parse(snap()) } } })); const h = out.length < 126 ? Buffer.from([0x81, out.length]) : out.length < 65536 ? Buffer.concat([Buffer.from([0x81, 126]), Buffer.from([out.length >> 8, out.length & 255])]) : null;
    s.write(Buffer.concat([h, out])); } catch {} });
  s.on("error", () => {}); });
srv.listen(PORT, "127.0.0.1");
const log = []; const ts = () => ((Date.now() - T0) / 1000).toFixed(2);
const at = (ms, f) => { if (NOSPAWN) pend_.push([ms, f]); else setTimeout(f, ms); };
const set = (k, s, t) => { const i = state.blocks.findIndex((b) => b.k === k); if (i < 0) state.blocks.push({ k, s, t }); else state.blocks[i].t = t; };
const rd = NOSPAWN ? { stdout: { on() {} }, on() {}, kill() {}, pid: 0 } : spawn("node", ["D:/repos/susurro/escucha/meet_captions.mjs", "--out", process.env.OUTF], { env: { ...process.env, MEET_CDP_PORT: String(PORT) } });
const pid = rd.pid; console.log("READER_PID", pid);
rd.stdout.on("data", (d) => { for (const l of d.toString().split("\n").filter(Boolean)) console.log(`[+${ts()}s] ${l}`); });
rd.on("exit", (c) => { console.log(`[+${ts()}s] READER EXIT code=${c}`); srv.close(); process.exit(0); });
// scenario
set("b1", "Alex", "Earlier we shipped the support fixes.");           // present before start -> backlog
at(1500, () => { set("b1", "Alex", "Earlier we shipped the support fixes. Now let us look at sprint two scope and the task board."); console.log(`[+${ts()}s] SCRIPT chatter Alex`); });
at(5000, () => { set("b2", "Sam", "Bernard, can you confirm"); console.log(`[+${ts()}s] SCRIPT Q begins`); });
at(5600, () => { set("b2", "Sam", "Bernard, can you confirm the beta pilot is restricted?"); console.log(`[+${ts()}s] SCRIPT Q COMPLETE (latency t0)`); });
at(9000, () => { set("b3", "Robin", "i think the pr"); });
at(9600, () => { set("b3", "Robin", "I think the PR is in review"); });
at(10300, () => { set("b3", "Robin", "I think the PR is in review, and the fix is not deployed yet."); });
at(10900, () => { set("b3", "Robin", "I think the PR is in review and the fix is not deployed yet. We need one approval."); });
at(14000, () => { set("b4", "You", "Yes, it is a restricted pilot."); });
at(17500, () => { console.log(`[+${ts()}s] SCRIPT dropping connection FM=${FM}`); if (FM === "tabgone") gone = true; if (FM === "chromedead") { srv.close(); srv.closeAllConnections?.(); } sock && sock.destroy(); });
at(20500, () => { if (FM !== "drop") return; set("b3", "Robin", "I think the PR is in review and the fix is not deployed yet. We need one approval. Also Pat will test it."); set("b5", "Sam", "Bernard what is the status of the email codes?"); console.log(`[+${ts()}s] SCRIPT post-drop speech`); });
at(24000, () => { if (FM !== "drop") return; URL_ = "https://meet.google.com/landing"; state.leave = false; state.blocks = null; console.log(`[+${ts()}s] SCRIPT call ends`); });
at(45000, () => { console.log("TIMEOUT"); rd.kill(); if (NOSPAWN) process.exit(0); });
