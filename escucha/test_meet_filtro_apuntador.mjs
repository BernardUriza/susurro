// Prompter mode of the wake filter (invented turns, no real transcript): node --test escucha/test_meet_filtro_apuntador.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { PUENTES, desdeEntorno } from "./meet_filtro.mjs";
import { F } from "./meet_fixtures.mjs";

const c = (n, quien, texto, ti = false) => `CACHO ${n} [10:33 ET · ${quien}]: ${texto}${ti ? " →TI" : ""}`;
const s = (x) => x * 1000;
const GUION = "Yesterday I merged three fixes. Today I am testing them. Nothing is blocking me.";
const nuevo = (extra = {}) => F({ contexto: 2, puentes: true, holdMs: 4000, maxHoldMs: 12000, hoja: () => GUION, ...extra });

test("default construction keeps the old wake format byte for byte", () => {
  const f = F();
  assert.match(f.paso(c(1, "Sam", "Bernard, can you confirm the pilot is restricted?", true), 0), /→TI$/);
});

test("the previous presenter wrapping up shows his script once, before anyone names him", () => {
  const f = nuevo();
  const o = f.paso(c(1, "Pat", "That's it for me.", true), 0);
  assert.match(o, /→TI \[ANTICIPO\].*‖ guion \(sin verificar\): Yesterday I merged/);
  assert.equal(f.paso(c(2, "Pat", "That's all, thanks everyone."), s(5)), null);
});

test("the moderator naming him after a wrap-up is his turn and carries the same script", () => {
  const f = nuevo();
  f.paso(c(1, "Pat", "That's it for me.", true), 0);
  const o = f.paso(c(2, "Sam", "Thank you Pat Bernard", true), s(3));
  assert.match(o, /→TI \[TURNO\].*‖ guion \(sin verificar\): Yesterday I merged/);
});

test("without a script the turn falls back to a fixed holding line, never an invented update", () => {
  const f = nuevo({ hoja: null });
  const o = f.paso(c(1, "Sam", "Bernard, you're up.", true), 0);
  assert.match(o, /\[TURNO\].*‖ puente: Hello\. Let me pull up my notes\./);
  assert.doesNotMatch(o, /guion/);
});

test("once he has delivered his update nobody anticipates or hands him the turn again", () => {
  const f = nuevo();
  f.paso(c(1, "You", "Yesterday I merged three fixes to staging for exports and chat."), 0);
  f.paso(c(2, "You", "Today I am testing them on staging and finishing the lookup fix, nothing blocking."), s(5));
  assert.doesNotMatch(f.paso(c(3, "Alex", "That's it for me.", true), s(20)) ?? "", /ANTICIPO/);
  assert.doesNotMatch(f.paso(c(4, "Sam", "Thanks Bernard", true), s(25)) ?? "", /TURNO/);
});

test("a correction while he holds the floor waits for the speaker to pause, then offers the neutral line once", () => {
  const f = nuevo();
  f.paso(c(1, "You", "I am still waiting on a review and the staging flags for the reports work, and I am testing three fixes today."), 0);
  assert.equal(f.paso(c(2, "Alex", "We never manage those flags that way, it is not even a thing."), s(3)), null);
  assert.equal(f.paso(c(3, "Alex", "Nothing is waiting on me there."), s(6)), null);
  assert.equal(f.tick(s(8)), null, "still talking: nothing yet");
  const o = f.tick(s(11));
  assert.match(o, /→TI \[ACLARA\].*‖ puente: Understood, thanks for clarifying\./);
  assert.match(o, /dijiste: I am still waiting/);
  assert.equal(f.tick(s(20)), null, "one line per moment, never a rephrasing");
});

test("a held line is dropped when Bernard speaks first or someone else takes the floor", () => {
  const f = nuevo();
  f.paso(c(1, "You", "I am still waiting on a review and the staging flags for the reports work, and I am testing three fixes today."), 0);
  f.paso(c(2, "Alex", "We never manage those flags that way, it is not even a thing."), s(3));
  f.paso(c(3, "You", "Understood, sorry about that."), s(6));
  assert.equal(f.tick(s(30)), null);
  const g = nuevo();
  g.paso(c(1, "You", "I am still waiting on a review and the staging flags for the reports work, and I am testing three fixes today."), 0);
  g.paso(c(2, "Alex", "We never manage those flags that way, it is not even a thing."), s(3));
  g.paso(c(3, "Sam", "Okay, moving on, thanks."), s(6));
  assert.equal(g.tick(s(30)), null);
});

test("a long monologue still yields one line at the cap, not one per sentence", () => {
  const f = nuevo();
  f.paso(c(1, "You", "I am still waiting on a review and the staging flags for the reports work, and I am testing three fixes today."), 0);
  for (let i = 0; i < 6; i++) f.paso(c(2 + i, "Alex", `We never manage those flags that way, point ${i} of the long answer.`), s(3 + i * 3));
  assert.match(f.tick(s(16)), /\[ACLARA\]/);
  assert.equal(f.tick(s(40)), null);
});

test("a named question gets the instant double-check line, an unclear fragment gets the clarify line", () => {
  const f = nuevo();
  assert.match(f.paso(c(1, "Sam", "Bernard, when does the pilot reach every organization?", true), 0), /‖ puente: Let me double-check that\./);
  const g = nuevo();
  assert.match(g.paso(c(1, "Sam", "Bernard and the?", true), 0), /‖ puente: Could you clarify that\?/);
});

test("a proposal about his work gets the follow-up line, which commits to nothing but a reply", () => {
  const f = nuevo({ holdMs: 0 });
  f.paso(c(1, "You", "The main thing I delivered this sprint is the reporting pilot for the finance team, and it is working well in staging."), 0);
  assert.match(f.paso(c(2, "Dana", "Personally think we should just turn it on for every report type.", true), s(10)), /\[PROPUESTA\].*Let me think about it and follow up on Slack\./);
});

test("the fixed lines are sayable: short plain sentences, no ids, no acronyms, no digits", () => {
  for (const [k, l] of Object.entries(PUENTES)) {
    for (const frase of l.split(/(?<=[.?!])\s+/)) assert.ok(frase.split(/\s+/).length <= 12, `${k}: ${frase}`);
    assert.doesNotMatch(l, /\d|#|[A-Z]{2,}|[A-Z]+-\d/, k);
  }
});

test("a script file is re-read at wake time, so the one Claude writes before the call is the one shown", async () => {
  const { mkdtempSync, writeFileSync } = await import("node:fs");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const p = join(mkdtempSync(join(tmpdir(), "hoja-")), "hoja.txt");
  writeFileSync(p, "STANDUP: I fixed uploads. They work again.\n");
  const f = nuevo({ hoja: p });
  assert.match(f.paso(c(1, "Sam", "Bernard, you're up.", true), 0), /guion \(sin verificar\): I fixed uploads\. They work again\./);
});

test("one switch: MEET_PUENTES=0 turns off the bridges AND the hold, restoring the plain wake", () => {
  const o = desdeEntorno({ MEET_PUENTES: "0", MEET_HOLD_MS: "4000" }, [], "no-such-file.json");
  assert.equal(o.puentes, false);
  assert.equal(o.holdMs, 0);
  const f = F(o);
  f.paso(c(1, "You", "I am still waiting on a review and the staging flags for the reports work, and I am testing three fixes today."), 0);
  const w = f.paso(c(2, "Alex", "Nothing is waiting on me there, honestly."), s(3));
  assert.match(w, /→TI \[RESPUESTA\]/, "no hold: the wake is immediate");
  assert.doesNotMatch(w, /puente|guion/);
  assert.equal(desdeEntorno({}, [], "no-such-file.json").holdMs, 4000);
});

test("names and topics come from configuration, never from the code", async () => {
  const { mkdtempSync, writeFileSync } = await import("node:fs");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const p = join(mkdtempSync(join(tmpdir(), "cfg-")), "c.json");
  writeFileSync(p, JSON.stringify({ otros: ["Zed"], temas: ["\\bcodename\\b"] }));
  const o = desdeEntorno({}, [], p);
  assert.deepEqual(o.otros, ["zed"]);
  assert.match(F(o).paso(c(1, "Alex", "The codename rollout is on track for the demo."), 0), /\[TEMA\]$/);
  assert.equal(F().paso(c(1, "Alex", "The codename rollout is on track for the demo."), 0), null);
  assert.equal(desdeEntorno({ MEET_OTROS: "Ann,Bo" }, [], p).otros.join(), "ann,bo");
  assert.deepEqual(desdeEntorno({}, [], "no-such-file.json").otros, []);
});

test("a line that merely ends in his name inside a sentence is not a turn handoff", () => {
  const f = nuevo();
  const o = f.paso(c(1, "Alex", "I will ask Bernard", true), 0);
  assert.match(o ?? "", /→TI/);
  assert.doesNotMatch(o ?? "", /TURNO/);
  const g = nuevo();
  assert.match(g.paso(c(1, "Sam", "Okay, Bernard.", true), 0), /\[TURNO\]/);
});

test("a bare you're welcome from someone else does not anticipate his script", () => {
  const f = nuevo();
  assert.equal(f.paso(c(1, "Alex", "You're welcome."), 0), null);
  assert.equal(f.paso(c(2, "Alex", "Back to you."), s(3)), null);
  assert.match(f.paso(c(3, "Alex", "That's it for me.", true), s(6)), /\[ANTICIPO\]/);
});
