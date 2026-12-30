# Evaluation data integrity

- **Status:** Accepted
- **Date:** 2026-12-30
- **Approved by user:** yes, 2026-12-30
- **Objectives affected:** all

## Rules
- No invented number, citation or result.
- Every measured number must trace to a file in `results/raw/` (run id, date, commit, hardware, parameters).
- Numbers from literature need a verified citation.
- Targets must be labelled as targets.
- Every derived value must be regenerable from raw data by a committed script in `eval/scripts/`, with the script path, commit and exact command stored in the output.
- Raw files are never edited.
- If a value does not exist, write "to be measured".
