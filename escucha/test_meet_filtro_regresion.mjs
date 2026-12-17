// Regression from a recorded review meeting (invented turns, no real transcript): node --test escucha/test_meet_filtro_regresion.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { mkdtempSync, existsSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { F } from "./meet_fixtures.mjs";

const AQUI = dirname(fileURLToPath(import.meta.url));
const c = (n, quien, texto, ti = false) => `CACHO ${n} [15:19 ET · ${quien}]: ${texto}${ti ? " →TI" : ""}`;
const s = (x) => x * 1000;

function presentacion(f) {
  f.paso(c(1, "You", "The main thing I delivered this sprint is the report templates pilot in the editor."), s(0));
  f.paso(c(2, "You", "Product accepted the initial generation behavior in both environments with some variability."), s(40));
  f.paso(c(3, "You", "The next step is a product decision about which scope to validate before expanding the pilot."), s(80));
  f.paso(c(4, "You", "Before we expand it to more document types or redraft workflows, yes, Dana, please"), s(100));
}

test("the facilitator asks Bernard to start: wake", () => {
  const f = F();
  assert.match(f.paso(c(1, "Sam Lee", "Bernard, are you ready to go next?", true), 0), /→TI/);
});

test("Product proposes expanding the pilot right after Bernard's turn: wake with no question and no name", () => {
  const f = F();
  assert.match(f.paso(c(0, "Alex Rivera", "The pilot quality looks good so far."), s(-20)), /\[TEMA\]/);
  presentacion(f);
  const o = f.paso(c(5, "Dana Kim", "Personally think that we could just allow it for all report types, since they have to be added by hand, and I could do it one at a time."), s(105));
  assert.ok(o, "the proposal produced no wake");
  assert.match(o, /→TI \[PROPUESTA\]/);
});

test("the same exchange does not wake again on every sentence, nor on backchannel while Bernard answers", () => {
  const f = F();
  presentacion(f);
  assert.ok(f.paso(c(5, "Dana Kim", "Personally think that we could just allow it for all report types and I could do it one at a time."), s(105)));
  assert.equal(f.paso(c(6, "Dana Kim", "I'm not sure that we need to do it one report at a time as far as allowing it."), s(112)), null);
  f.paso(c(7, "You", "That works for me, and the field only appears on a report type once we add it, right?"), s(125));
  assert.equal(f.paso(c(8, "Dana Kim", "Exactly!"), s(127)), null);
  f.paso(c(9, "You", "Two things."), s(129));
  assert.equal(f.paso(c(10, "Dana Kim", "Okay."), s(131)), null);
  assert.equal(f.paso(c(11, "Dana Kim", "Thank you so much for the reports work."), s(150)), null);
});

test("the facilitator asks whether Bernard is finished: wake", () => {
  const f = F();
  presentacion(f);
  assert.match(f.paso(c(12, "Sam Lee", "Was that everything Bernard?", true), s(160)), /→TI/);
});

test("once Bernard closes his turn, the next presenter does not wake", () => {
  const f = F();
  presentacion(f);
  f.paso(c(13, "You", "Yes, that would be it"), s(162));
  assert.equal(f.paso(c(14, "Sam Lee", "Awesome!"), s(163)), null);
  assert.equal(f.paso(c(15, "Pat Morgan", "So most of my sprint went into the document auditor."), s(170)), null);
  assert.equal(f.paso(c(16, "Pat Morgan", "For a multi form packet and?", true), s(180)), null);
  assert.equal(f.paso(c(17, "Pat Morgan", "Is the translate feature where?", true), s(260)), null);
  assert.equal(f.paso(c(18, "Sam Lee", "Anything you want to show in particular or?", true), s(265)), null);
});

test("rhetorical upspeak from a lead talking to someone else: silence", () => {
  const f = F();
  assert.equal(f.paso(c(1, "Alex Rivera", "Robin is going to walk through the connector work next."), 0), null);
  assert.equal(f.paso(c(2, "Alex Rivera", "And you know what's on the roadmap?", true), s(5)), null);
  assert.equal(f.paso(c(3, "Alex Rivera", "Most of?", true), s(8)), null);
  assert.equal(f.paso(c(4, "Alex Rivera", "When?", true), s(10)), null);
  assert.equal(f.paso(c(5, "Alex Rivera", "Or, you know, changes come through the?", true), s(14)), null);
  assert.equal(f.paso(c(6, "Alex Rivera", "And, you know, see if it resonates outside of just our group here, so?", true), s(20)), null);
});

test("a teammate describing unrelated work: silence", () => {
  const f = F();
  assert.equal(f.paso(c(1, "Lee Park", "I refactored the connector retry logic this week."), 0), null);
  assert.equal(f.paso(c(2, "Lee Park", "It now handles the token refresh on its own."), s(6)), null);
});

test("a proposal about Bernard's work outside his turn is urgent and skips the spacing", () => {
  const f = F();
  assert.match(f.paso(c(1, "Alex Rivera", "The pilot quality looks good so far."), 0), /\[TEMA\]/);
  assert.match(f.paso(c(2, "Dana Kim", "I think we should turn the pilot on for the review workflow as well."), s(10)), /→TI \[PROPUESTA\]/);
});

test("the wake carries the previous turns so no tool call is needed to answer", () => {
  const f = F({ contexto: 2 });
  presentacion(f);
  const o = f.paso(c(5, "Dana Kim", "Personally think that we could just allow it for all report types."), s(105));
  assert.match(o, /antes: .*You: Before we expand it/);
});

test("STOP kills every owned process even with nothing else done first", async () => {
  const dir = mkdtempSync(join(tmpdir(), "escucha-stop-"));
  const pidf = join(dir, "filtro.pid");
  const hijo = spawn(process.execPath, [join(AQUI, "meet_filtro.mjs"), "--pid-file", pidf], { stdio: ["pipe", "ignore", "ignore"] });
  const fin = new Promise((r) => hijo.on("exit", r));
  for (let i = 0; i < 50 && !existsSync(pidf); i++) await new Promise((r) => setTimeout(r, 100));
  assert.equal(readFileSync(pidf, "utf8").trim(), String(hijo.pid));
  const r = spawnSync(process.execPath, [join(AQUI, "meet_parar.mjs"), dir], { encoding: "utf8" });
  assert.match(r.stdout, /PARADO/);
  await Promise.race([fin, new Promise((_, rej) => setTimeout(() => rej(new Error("the filter survived STOP")), 5000))]);
});
