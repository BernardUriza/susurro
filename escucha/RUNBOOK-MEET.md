# /escucha on Google Meet: one-page runbook 

Canonical command: the global `escucha.md` slash command (edit it at its source, never in the copy that runs).
Tool code: this repo (`D:/repos/susurro`, branch `master`). Session policy + facts: `escucha/sesiones/meet-<label>/contexto.md` (gitignored).

## BEFORE MEETING
1. Chrome with remote debugging answers: `node D:/repos/susurro/escucha/meet_captions.mjs --detectar` prints `SIN-MEET` now (Chrome up, no Meet yet) or `MEET <id> EN-LLAMADA captions=on|off`. `SIN-CHROME` = the debug Chrome on 127.0.0.1:9222 is not running.
2. Join the Meet in that Chrome (the one on 9222). Do not close the demo tabs.
3. Optional self-check: `cd D:/repos/susurro && node --test escucha/test_meet_captions.mjs escucha/test_meet_filtro.mjs escucha/test_meet_filtro_regresion.mjs` (27 tests, all pass).
Ready = detect shows your Meet tab (EN-LLAMADA or SIN-LLAMADA in the lobby).

## START (one instruction, typed in the Claude console)
`/escucha <label> — follow the policy and context in D:/repos/susurro/escucha/sesiones/meet-<label>/contexto.md`
Claude then: detects the tab, launches the reader, arms the filtered Monitor, and replies with one line `👂 Escuchando Meet (captions on).`

## DURING
- Suggestions appear in the terminal only. The decision is made by the Claude session; the scripts only decide WHEN it wakes.
- Question naming you (or an unaddressed question): wakes immediately (reader+filter ~0.7 s after Meet closes the sentence). Model time on top is not measured.
- On-topic statements (incidents, deploys, approvals, commitments): at most one wake per 90 s (`MEET_GAP_S`). Everything else: silence.
- Format: whatever the escucha command defines (the spoken line starts with `DI ESTO:`); the filter only decides when to wake, never what to say.

## RECOVER
- Captions vanish: the reader presses the captions button (or `c`) itself and prints `captions estaban apagados: los encendí`; a `⚠` line means the Meet DOM changed: ask Claude to fix selectors (command rule D).
- Chrome socket drops while the tab lives: the reader reconnects by itself (`↻ reconecté…`, no repeated sentences). Tab gone: `FIN`. Chrome on 9222 dead for 20 s: `MURIO`; restart Chrome and rerun START.
- Reader died: say "relanza el lector" (same commands as START; backlog on screen is not re-emitted).

## STOP
Say "para" (or "stop"). Claude runs, in this order: TaskStop on the Monitor, TaskStop on the reader, then
`node D:/repos/susurro/escucha/meet_parar.mjs D:/repos/susurro/escucha/sesiones/meet-<label>`
which kills only the PIDs in `lector.pid` / `filtro.pid` (after checking the PID still runs our script) and prints `PARADO` / `ya parado`. The `checklist-first` gate does not block TaskStop (`gates/checklist-first.py:71,521`); the meet_parar call is a Bash call, so if the gate is armed, TaskCreate the stop order first (same message).
Manual fallback if Claude is unavailable: close the Meet tab (reader prints FIN and exits within seconds, the filter exits 0.5 s after FIN), or `Stop-Process -Id <pid in lector.pid>` / `<pid in filtro.pid>`.
Check: `Get-CimInstance Win32_Process -Filter "Name='node.exe'" | ? { $_.CommandLine -match 'meet_captions|meet_filtro' }` returns nothing.

## LIMITATIONS
- STATUS: NOT READY for unattended reliance. One real meeting failed: a proposal with no name, no question mark and no topic keyword produced no wake. The filter is now stateful (floor, invited speaker, proposals, backchannel) and passes that regression, but it has not yet been proven live from the first minute of a meeting.
- Intent is detected by regexes and turn state, not understanding: a proposal phrased outside `PROPUESTA`/`TRIGGERS`, made more than 30 s after Bernard's last sentence, is not seen. A wake is queued in about 1 s but reaches Claude only when the session is idle: a session busy with other work (or compacting) delays it by that whole turn, so the listening session must do nothing else.
- Meet captions are English only if the call language is English. Names mis-transcribed as something other than bernard/bernie will not count as "addressed to you".
- Data: every caption line is written to `escucha/sesiones/meet-<label>/transcripcion.txt` and to the reader's task output file under `%TEMP%\claude\...\tasks\<id>.output`; the session context also holds what Claude read. Delete after: `rm -rf D:/repos/susurro/escucha/sesiones/meet-<label>/transcripcion.txt` and the two `.output` files (reader and monitor). Tell participants captions are being read if your consent norms require it; that is your call.

## CONFIGURATION: who is "someone else" and which topics wake
Neither list is hard-coded. The filter reads `escucha/meet_config.local.json` (untracked, gitignored) or the env vars; env wins.
```json
{ "otros": ["first names of the people who usually speak in your calls, lower case"], "temas": ["extra topic regex sources, e.g. \\bproject-codename\\b"] }
```
Env: `MEET_OTROS=alex,sam` `MEET_TEMAS=codename|\bticket-123\b` `MEET_CONFIG=<other json path>`. Without a file the filter still works, but it cannot tell a question to a teammate from a question to you.
Prompter mode: `MEET_PUENTES=0` switches the fixed bridge lines AND the hold-until-pause off together (plain wake format). `MEET_HOLD_MS` / `MEET_MAXHOLD_MS` tune the hold when it is on.
