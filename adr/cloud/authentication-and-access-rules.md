# Authentication and access rules

- **Status:** Accepted
- **Date:** 2027-01-01
- **Approved by user:** yes, 2027-01-01
- **Objectives affected:** O3, O4

## Question
How do caregivers and devices log in, and who may see what?

## Options
| Option | For | Against |
|---|---|---|
| Random tokens, stored hashed | Withdrawn at once; simple | One database lookup per request |
| JWT | No lookup | Cannot be withdrawn without a list; signing key to protect |
| Client certificates for devices | Strong | Harder to issue and renew |

## Decision
Random tokens for caregivers and devices; Argon2id for passwords; usernames, no e-mail addresses.

## Rules
- Only hashes of passwords, tokens, device keys and pairing codes are stored.
- Anyone can create an account. It sees nothing until it is linked to a device.
- I add a device on the server. Whoever enters its first code (valid 24 h) becomes the owner. The owner makes codes for others (valid 15 minutes). A code works once.
- Linked caregivers see the whole history of the device.
- Not linked gives 404, the same as "does not exist". Linked but not the owner gives 403.
- The owner can remove anyone; the others only themselves. If the owner leaves, the longest-linked caregiver becomes the owner. If nobody is left, the incidents and clips of the device are deleted.
- Withdrawn access also closes open connections and calls.
- Login, sign-up and pairing attempts are limited.
- Tokens never appear in URLs or logs.
- Every route is in the access test table.

## Evidence
Lifetimes, limits and hash settings: chosen, not measured.

## Consequences
- A forgotten password is reset by me on the server.
- The attempt limits start again when the server restarts.

## Open questions
None.
