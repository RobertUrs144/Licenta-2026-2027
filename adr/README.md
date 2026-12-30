# Architecture Decision Records

One decision, one file, one place. Everything else links to it.

- **Folders:** `edge/`, `cloud/`, `eval/`, `shared/`, each with an `INDEX.md`. Read the index first, then only the ADRs you need.
- **File names:** `<area>-<topic>.md`, as listed in the index.
- **Writing:** copy `TEMPLATE.md`. An ADR file is created only after the user approves its content.
- **Status values:**
  - `Open`: a question, nothing decided
  - `Answered, ADR awaiting approval`: the user gave a direction (see `STEP.md`), the ADR is not written yet
  - `Accepted`: binding
  - `Superseded by <file>`: kept for history
- **Conflicts** between ADRs, or between an ADR and code, are reported as "NEEDS USER DECISION".
- Numbers in ADRs follow `shared/evaluation-data-integrity.md`.
