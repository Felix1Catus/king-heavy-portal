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
| 15 | A campaign is credited with leads and rentals that arrive within 30 days after the message reached the person. Is 30 days right? | 30 days | D-224 |
| 16 | The reply rate divides by every number in the set, including people left out for not having said yes. Right, or only those it was delivered to? | both are shown; the whole set first | D-223 |
| 17 | A confirmation or "you're signed up" text goes at once, at any hour, so a stranger typing a number into `/offers` can make it get a text at night. Hold these to daytime? | at once, as the spec says | backend.md section 3 |
| 18 | One internet address may try `/offers` 30 times a day and at most 5 in 10 minutes, and 30 confirmations an hour go out in all, so one person could use up an hour's sign-ups. Tighten it, at the cost of a busy counter QR code? | as built | D-227 |
| 19 | A reply such as "I don't have a truck" sounds like a no to the portal and holds offers until somebody presses "It is not a no". Right? | held: missing one offer costs less than texting somebody who said stop | D-202 |

Every row of `DECISIONS.md` approved by "builder" is unconfirmed.

Before the chat goes on the website: `RUNBOOK.md`, "Put the website chat in front of visitors".

## Before the first real offer goes out

Nothing real can be sent yet. In this order:

1. **Nobody may be sent offers yet.** Importing contacts gives no permission. Each customer must say
   yes themselves: the sign-up page (`/offers`, for a QR code at the counter), or Record opt-in on
   their contact page, and then they reply YES or press the button in the email. There is no bulk
   way, on purpose. Start collecting these early.
2. Twilio and Postmark accounts in the company name (X2), and a server (X3).
3. The phone carriers' approval of a marketing texting registration. Then, in Company settings: the
   two Twilio Messaging Services, the two sending numbers and the keys under Connect your accounts,
   then "marketing texts switched on" in Company settings.
4. For email: the Postmark key, the marketing sender email, its SPF, DKIM and DMARC records, a
   Broadcast stream, the legal company name and postal address, and, to have replies come into the
   portal, a reply domain.
5. Offer wording approved by your lawyer (X5), published under Consent wording, and the privacy
   policy address.
6. Your approval of the first message. Send it to the test list first; then turn test mode off.

`RUNBOOK.md` has the technical steps.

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

## Connect your accounts

| # | question or gap | until answered |
|---|---|---|
| C1 | The steps on the page for Postmark, Twilio, Meta, Cloudflare and Google Ads have not been checked against those sites' screens today, and their menu names change. | follow the provider's own screens where they differ |

## Facebook Messenger

| # | question or gap | until answered |
|---|---|---|
| M1 | Which company documents will you give Meta for Business Verification? Which ones are enough is not confirmed. | the portal works for testers only |
| M2 | Is there a privacy policy page that names Messenger, and data deletion instructions? Meta asks for both before the app goes Live. | the app cannot go Live |
| M3 | Who on the team watches the Page inbox? "Talk to a person" sends people there. | an alert is sent to every active staff user and the main number |
| M4 | Not tried against the real Facebook: sending, the menu button, webhook delivery, App Review. | proved against a pretend Meta only |

## Equipment return inspections

| # | question or gap | until answered |
|---|---|---|
| E1 | Inspection photos are not in the nightly database dump. Where should they be copied? | keep the phone's own copies and add them to the Towbook call; do not count on the portal as the only store |
| E2 | Should there also be a delivery inspection, so that return fuel, hours and damage are compared by the portal? | the driver may type the delivery fuel and hours; damage is compared by eye |
| E3 | The type of some attachments is not recorded in the equipment register. | shown by number and serial alone |
