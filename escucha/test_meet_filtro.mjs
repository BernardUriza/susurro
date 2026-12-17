import test from "node:test";
import assert from "node:assert/strict";
import { F } from "./meet_fixtures.mjs";

const c = (n, quien, texto, ti = false) => `CACHO ${n} [14:20 ET · ${quien}]: ${texto}${ti ? " →TI" : ""}`;

test("chatter that is not on topic stays silent", () => {
  const f = F();
  assert.equal(f.paso(c(1, "Alex", "Thanks everyone, let us get started with the board."), 0), null);
  assert.equal(f.paso(c(2, "Sam", "Great, I will share my screen now."), 1000), null);
});
test("a question that names Bernard is urgent and ignores the spacing", () => {
  const f = F();
  assert.match(f.paso(c(1, "Sam", "Bernard, can you confirm the pilot is restricted?", true), 0), /→TI$/);
  assert.match(f.paso(c(2, "Sam", "Bernard what is the status of the email codes?", true), 2000), /→TI$/);
});
test("a question addressed to someone else is not a wake-up", () => {
  const f = F();
  assert.equal(f.paso(c(1, "Alex", "Robin, did you finish the walkthrough?", true), 0), null);
});
test("an unaddressed question wakes once", () => {
  const f = F();
  assert.match(f.paso(c(1, "Casey", "Does anyone know who owns the Slack alert?", true), 0), /→TI$/);
});
test("on-topic statements wake at most once per gap and say what was skipped", () => {
  const f = F({ gapMs: 90000 });
  assert.match(f.paso(c(1, "Robin", "The export fix is deployed already."), 0), /\[TEMA\]$/);
  assert.equal(f.paso(c(2, "Robin", "And the beta is general availability next week."), 30000), null);
  const o = f.paso(c(3, "Alex", "The pilot goes to every org on Friday."), 91000);
  assert.match(o, /\[TEMA\].*\+1 frases omitidas/);
});
test("Bernard's own speech never wakes and marks an answer in progress", () => {
  const f = F();
  assert.equal(f.paso(c(1, "You", "Yes, the pilot is restricted."), 0), null);
  assert.match(f.paso(c(2, "Sam", "Bernard, and the second one?", true), 3000), /\[BERNARD-HABLANDO\]$/);
  assert.doesNotMatch(f.paso(c(3, "Sam", "Bernard, and the third one?", true), 20000), /HABLANDO/);
});
test("control lines always pass, and an unrelated line is dropped", () => {
  const f = F();
  for (const l of ["FIN: la llamada terminó", "MURIO: el 9222 no contesta", "⚠ captions apagados", "↻ reconecté", "BACKLOG 3 bloques"]) assert.equal(f.paso(l, 0), l);
  assert.equal(f.paso("Captions-ish noise", 0), null);
});
