# Open questions for the owner

Stages 0 and a are built, on test data only.

## Questions

| # | question | until answered | from |
|---|---|---|---|
| 1 | Who creates the private GitHub repository? Until then commits are local and CI has never run. | commits stay local | task S1 |
| 2 | Is it right that a request to talk to a person always makes a lead? | yes, once a phone number is given | chat.md section 3 |
| 3 | Are Move up and Move down buttons enough to reorder chat buttons, instead of dragging? | yes | chat.md section 7 |
| 4 | Should a handover after a partial-lead alert send a second alert? | no; the lead is marked and due at once | chat.md section 4 |
| 5 | Should an automatic email or text to the visitor be attachable to any chat step? | no; only after Confirm | tasks.md, Owner to confirm 3 |
| 6 | If marketing text registration is late or refused, may the project finish with texts shown only on the fake provider? | no; launch checks wait for it | tasks.md, Owner to confirm 5 |
| 7 | Staff see contacts and press Do not contact; only Managers and Admins change, merge, import and export. Right? | as built | D-029, D-030, D-036, D-041 |
| 8 | Unit counts in the catalog are 317G 4, 325G 3, 35P 1 (the website's feed, which counts one unit kept out of use). Right? | as seeded; used by nothing yet | D-024 |

Every row of `DECISIONS.md` approved by "builder" is unconfirmed.

## Needed from outside before stage a can close (errands of `tasks.md`)

| id | what | what waits for it |
|---|---|---|
| X2 | Google Cloud, Postmark, Twilio and Cloudflare accounts in the company name | the server, live mail, backups |
| X3 | DNS control | the server's address, SPF and DKIM |
| X4 | A sample Towbook export | the last check of the import (A21) |
| X8 | Names for Admin, Manager and Staff, and the team's test-list addresses and numbers | the role check on the server |
| X10 | The dump key pair: public key committed as `ops/backup-public.asc` (expiry "never"), private key kept offline | the nightly dump |

X5 (lawyer) is not needed for stage a, but no consent box has any effect until an Admin publishes
wording.
