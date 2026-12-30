# Thesis 2026-2027: Edge-Cloud IoT Fall Detection & WebRTC PTT Companion

## Context
Bachelor's thesis (UPT). Edge-cloud system on a Raspberry Pi 5: fall detection on the edge (only event clips leave the device), voice check-in with caregiver escalation, push-to-talk voice.
Core claim, protected first: the measured comparison of voice transports (O3 + O5).
Advisor: Conf. dr. ing. Bogdan Răzvan. Source of truth: `docs/proiect.md`, `docs/evaluare.md`, `docs/literatura.md`, `docs/plan-bilunar.md`.
Newer decisions that these docs do not reflect yet are in `STEP.md`; pending doc edits are in `STATUS.md`.

## GOLDEN RULE
If you are unsure about anything, do NOT guess. Ask me (AskUserQuestion) before acting. Sub-agents list open questions in their report; the main session asks me.

## THESIS RULES
1. **Integrity.** No invented number, citation or result. Every measured number must trace to a file in `results/raw/` (run id, date, commit, hardware, parameters). Numbers from literature need a verified citation; targets must be labelled as targets. Every derived value must be regenerable from raw data by a committed script in `eval/scripts/`, with the script path, commit and exact command stored in the output. Raw files are never edited. If a value does not exist, write "to be measured".
2. Verify every source (title, authors, year, DOI/URL) before it enters `docs/literatura.md`. Never cite from memory.
3. Hardware: I run on the Pi, you give me the commands. Never claim you ran or measured something on the hardware.
4. Objectives and their thresholds change only with my approval, in `docs/` and in an ADR.
5. FPS means the detector's processing rate, not the live video feed.
6. Targeted edits only; no full rewrites unless I ask. Read a file before modifying it.
7. No secrets in the repo (`.env`, keys, tokens). Check before every commit.
8. Commit only after asking me. Short message, first person, no labels, no co-author line.
9. Recordings of people are never committed.

## STACK
- Edge: Python on Raspberry Pi OS 64-bit, ONNX Runtime / NCNN, aiortc, Opus. OS release: see Blockers in `STEP.md`.
- Backend: self-hosted on a cloud VM: FastAPI, PostgreSQL, coturn. No BaaS; FCM only as a push wake-up without personal data.
- Client: React Native (Expo development build), Android first. A scripted laptop client runs the latency matrix.
- Evaluation: Python scripts, tc netem, PESQ/STOI, Wilson intervals. Thesis text: LaTeX.

## STRUCTURE
- `src/{edge,server,client}/` code, `tests/` tests and benches, `hardware/` wiring (created when they get content)
- `eval/{scenarios,scripts,figures}/` experiment definitions, all computing scripts, generated plots
- `results/raw/` one file per run, append-only; `results/derived/` script outputs with provenance
- `adr/` decisions, `docs/` specification, `thesis/` chapters, `.claude/` agents and hook

## COMMANDS (none exist yet)
- planned: `pytest` and `ruff check` on `src/`, `tests/`, `eval/`
- planned: `python eval/scripts/run_scenario.py <scenario>`
- planned: `python eval/scripts/power_sampler.py` (`vcgencmd pmic_read_adc` to CSV)

## ADR
Decisions live in `adr/` and are binding. Write one only after I approve it. Report a conflict between ADRs, or between an ADR and code, as "NEEDS USER DECISION"; do not resolve it yourself.

## WORKFLOW (9 steps, run by the main session; sub-agents do not call each other)
1. adr-lookup + code-searcher, in parallel
2. Ask me all open questions, in small groups, with a recommended option
3. architect proposes the design and an ADR draft
4. I approve; you write the ADRs; adr-lookup checks consistency; conflicts come to me
5. Implement, contracts and data formats first
6. qa-tester writes and runs the tests
7. In parallel: code-reviewer, constraints-reviewer, adr-lookup (code vs ADR)
8. Fix blockers and majors; repeat 6-7 until clean
9. Update `STEP.md` and `STATUS.md`, tell me what you did on your own initiative, ask before committing

**Hardware steps:** write "Run on the Pi: <exact command>" in `STEP.md` and give me the command. I run it and paste the output or add the run file. Work that depends on the result waits. Close Claude Code on the Pi before any measurement.
As needed: literature-verifier for sources, eval-analyst for statistics and plots, thesis-reviewer after each chapter draft. Anything that shares the Pi, a port, the database or `results/` runs one at a time.
