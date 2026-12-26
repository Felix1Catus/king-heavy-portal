# Open questions for the owner

Stages 0 and a are built, on test data only; so are the website chat of stage b and the chat editor of
stage c (`PROGRESS.md`).

## Questions

| # | question | until answered | from |
|---|---|---|---|
| 2 | Is it right that a request to talk to a person always makes a lead? | yes, once a phone number is given | chat.md section 3 |
| 3 | Are Move up and Move down buttons enough to reorder chat buttons, instead of dragging? | yes | chat.md section 7 |
| 4 | A request for a person, or a sent request, after the unfinished-chat alert sends one more alert. Right? | yes, as built | D-123 |
| 5 | Should an automatic email or text to the visitor be attachable to any chat step? | no; only after Confirm | tasks.md, Owner to confirm 3 |
| 6 | If marketing text registration is late or refused, may the project finish with texts shown only on the fake provider? | no; launch checks wait for it | tasks.md, Owner to confirm 5 |
| 7 | Staff see contacts and press Do not contact; only Managers and Admins change, merge, import and export. Right? | as built | D-029, D-030, D-036, D-041 |
| 8 | Unit counts in the catalog are 317G 4, 325G 3, 35P 1 (the website's feed, which counts one unit kept out of use). Right? | as seeded; used by nothing yet | D-024 |
| 9 | Will Towbook permit the portal to read your calls, in writing, or give you an API token? | the Towbook sign-in stays in practice mode (`PROVIDER_TOWBOOK=fake`); upload a file | D-132 |

| 9 | While test mode is on, may staff alerts go to every active user without the test list? | no; the home page names who is left out | spec tasks.md B21 |
| 10 | May the chat ask for name and phone right after the machine? Today the phone is the ninth question, and a visitor who leaves before it leaves no lead. | the brief's order | chatengine/default_flow.json |
| 11 | Should "Something else" and "Talk to a person" also offer optional name and "what do you need" boxes after the phone number? | they ask for the phone only | chat.md section 3 |
| 12 | Is (904) 204-9225 (chat.md section 6) the office number to show in the chat? | blank until an Admin types it | |
| 13 | Restoring an old chat version puts it on the website with one click, and you cannot look inside a version first. Should it ask, or show the version first? | one click, as the spec says; the versions window says so | chat.md section 9, D-199 |
| 14 | Should the "Goes to" list offer "a new step", so a button and its step are made in one go? | no; Add step, then connect | chat.md section 7 |

Every row of `DECISIONS.md` approved by "builder" is unconfirmed.

Before the chat goes on the website: `RUNBOOK.md`, "Put the website chat in front of visitors".

## The Towbook sign-in import, not yet seen against Towbook

- No live sign-in or read has been tried. The sign-in form and the fields of a call were looked at
  once, names only, on 25 December. A captcha, a second code, or an address limit on your Towbook
  plan would stop it; upload a file then.
- In the 40 calls looked at, every contact had a phone and none had an email or an address. Expect a
  phone list.
- Towbook's answers are read as they were that day. If they change, the page says so and nothing is
  imported.
- Whether Towbook locks an account after wrong passwords, and after how many, is not known. The
  portal's own limit (D-134) is a guess on the careful side.

## What the import's heading and lock rules still get wrong

Found and tried with made-up sheets; no real export has been seen (X4). The person importing sees
which row was taken for the headings and samples of every open column, and should check both. Say if
any of these matters for a real export.

| sheet | what happens | why it stays |
|---|---|---|
| "Social" written over "Security #" | the column is open | neither word is private alone; reading two lines as one heading is not built |
| the upper heading line holds a word only in column A ("License" over "State", "Card" over "Number") | the column under it is open | it looks like a title ("Licensed to:"), and closing by titles shut phone and name columns (D-094) |
| the second heading line holds a digit ("Birth (MM/DD/Y4)") | that line closes no column | a digit is what tells data from headings |
| the second line has, under a column the portal reads, a word not listed in D-098 ("Renter" over "Tel.") | that line closes no column | accepting any word would take a person's row for headings |
| no heading row at all, or headings naming nothing the portal knows | a later row, such as a walk-in, can be taken for the headings, and the rows above it are not imported | the price of D-099: skipping every narrower row also skipped the real headings under a letterhead |
| the first person has no phone, the name column has a heading the portal does not know ("Account Name"), and a phone or email column says "No", "Phone" or "E-mail" | that row is read as a second heading line, and a column where it says "Gift Card" or "Plate Compactor" is closed | the price of D-098 |
| a merged "Driver License" group heading over "Number", "State", "Expires" | only the first column under it is closed | the cells to the right of a merged heading read as blank |
| a plate or licence column headed "Tag #", "DLN" or "DL_Number" | the column is open | not on the locked word list; "tag" alone would also close the portal's own Tags column |
| a title such as "Lic # CGC0000" or "Plate compactor" directly above the headings, no blank row | a column with a heading the portal does not know ("Owner Name") is closed | it looks like a group heading (D-094) |
| a tab file whose title holds two commas and whose rows hold "street, city, ST" addresses | read as comma separated, and the screen has no control to change it | older behaviour; save the file as .xlsx meanwhile |

Also known: pressing Save twice while adding a new number on a contact saves it, then says a contact
already has this number.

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

## Equipment return inspections

| # | question or gap | until answered |
|---|---|---|
| E1 | Inspection photos are not in the nightly database dump. Where should they be copied? | keep the phone's own copies and add them to the Towbook call; do not count on the portal as the only store |
| E2 | Should there also be a delivery inspection, so that return fuel, hours and damage are compared by the portal? | the driver may type the delivery fuel and hours; damage is compared by eye |
| E3 | The type of some attachments is not recorded in the equipment register. | shown by number and serial alone |
