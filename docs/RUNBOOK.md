# Runbook

## Run it on a laptop (Linux or WSL2 with Docker)
```bash
uv sync --locked
docker run -d --name portal-pg -e POSTGRES_USER=portal -e POSTGRES_PASSWORD=dev -e POSTGRES_DB=portal \
  -p 127.0.0.1:5432:5432 -v portal-pg18:/var/lib/postgresql postgres:18.7-trixie
printf 'DATABASE_URL=postgresql://portal:dev@127.0.0.1:5432/portal\nDJANGO_SECRET_KEY=local-only\nPROVIDER_SMS=fake\nPROVIDER_EMAIL=fake\nFORCE_TEST_MODE=1\n' > .env.local
uv run python -c 'from cryptography.fernet import Fernet; print("FIELD_ENCRYPTION_KEYS=" + Fernet.generate_key().decode())' >> .env.local
export UV_ENV_FILE=.env.local
uv run python manage.py migrate
uv run python manage.py createcachetable
uv run python manage.py createsuperuser
uv run python manage.py runserver
# Background jobs, each in its own terminal (with UV_ENV_FILE set):
uv run python manage.py procrastinate worker --name=rt --queues=alerts,default --concurrency=4
uv run python manage.py procrastinate worker --name=bulk --queues=bulk --concurrency=1
```
`/healthz/web` says whether the web process reaches the database; `/healthz` also wants a heartbeat
from both workers in the last 3 minutes, so it says `fail` for up to a minute after a start.

To try the import, use the made-up spreadsheets in `tests/db/fixtures/imports/`. Uploads are kept in
`media/` (git-ignored). With `PROVIDER_EMAIL=fake` a password reset mail goes nowhere.

## People and sign-in
- The owner is the superuser made with `createsuperuser`. Everyone else is added by the owner or an
  Admin under Users, with one of the roles Admin, Manager or Staff.
- The owner, Admins and Managers are asked to set up an authenticator app at their first sign-in;
  the page also gives recovery codes to keep. "Skip for now" passes it; it can be set up later under
  "Two-factor authentication" in the account menu, and is needed to change the test list, test mode
  or a provider key.
- Lost phone: the owner deletes that person's entry under Authenticators. If the owner has lost both
  the phone and the codes, on the server:
  `manage.py shell -c "from allauth.mfa.models import Authenticator as A; A.objects.filter(user__email='owner@example.com').delete()"`
- Forgotten password: "Forgot your password?" on the sign-in page, once mail is live (below). Until
  then, on the server: `manage.py changepassword someone@example.com`.

## Mail
Password reset, error mail and notes to the owner are Django mail. All of it passes the test list:
while test mode is on, only listed addresses receive anything, team members included. With
`PROVIDER_EMAIL=fake` nothing leaves at all. Lead alerts go through the send gate, which has the same
test list; with `PROVIDER_EMAIL=live` they leave through the same Postmark token and alerts sender
email. Campaigns are not built.

To turn live mail on (needs the Postmark account and DNS access, errands X2 and X3):
1. In Postmark add the sending domain and publish the DKIM TXT record and the Return-Path CNAME it
   shows. The Return-Path record is what makes SPF pass for the domain.
2. In the portal save the server token under Provider keys, and set "alerts sender email" under
   Settings to an address of that domain.
3. Put the team's addresses on the test list, those in `ADMIN_EMAILS` included.
4. In `app.env` set `PROVIDER_EMAIL=live` and `ADMIN_EMAILS=`, then restart `web`, `worker` and
   `worker-bulk`.
5. Ask for a password reset for a listed person and check in the received message's headers that
   `spf=pass` and `dkim=pass`.

## Connect your accounts
Sidebar, Settings, "Connect your accounts" (also linked from the home page under "Still to set up").
One page with a box for each value and key that waits on the company: Company (with the optional
EIN), Email, Texting, Facebook Messenger, Website and privacy, and the optional Turnstile and Google
Ads keys. It lists what is still missing and gives the webhook addresses to copy.

- Each part has its own Save button. A blank key box keeps the saved key. A key is never shown
  again; remove one under Provider keys.
- When a part is refused, the good keys typed into it are still saved and the page names them.
- Saving a key needs the Admin or owner role and an authenticator app. The other boxes save without
  the app.
- Saving does not switch real sending on. That is `PROVIDER_EMAIL`, `PROVIDER_SMS` and
  `PROVIDER_MESSENGER` in `app.env` on the server. Where a provider is already live, what is saved
  is used at once. Privacy address, chat sites, office phone and Turnstile take effect at once.
- The Postmark webhook password and the error mail addresses stay on the server.

The sections below still name Provider keys, Company settings and Messenger settings; the same
values can be typed on this page.

## Put the website chat in front of visitors
The home page lists what is still unset under "Still to set up". In order:
1. Live mail (above). Until then nobody is emailed about a lead.
2. Test mode: while it is on, every user's address and every extra alert address must be on the test
   list, or their alert fails. Do this again whenever a user is added.
3. Settings, "office phone": the number the chat shows. Blank means it shows none.
4. Settings, "sites that may show the chat": the website's exact addresses, with and without `www`,
   for example `https://www.example.com,https://example.com`. Blank means the website cannot show
   the chat.
5. Settings, "privacy policy address".
6. The main alert number, then "Send test alert" (texts need the Twilio keys and Messaging Services; see "Texts, replies and provider reports").
7. Publish the consent wording once the lawyer has approved it; without it the chat asks for none.
8. On the website, before `</body>`, the call link and the script tag of `chat.md` section 6. Try it
   first on `/chat/test`.

The website's existing quote form is not connected (tasks B18, B19): keep reading its inbox.

## Change the chat (the chat editor)

Admins and Managers: "Chat editor" in the sidebar, or on the home page.

- Changes are saved as a draft as you make them. Visitors see them only after Publish. Test chat,
  beside the chart, runs the draft and sends nothing.
- Publish is refused while something would break a chat, and says what. Read the warnings it lists
  too: an alert sent before the name and phone question says neither.
- To go back: Versions, then Restore. It is on the website at once. Chats already open keep the
  version they started on.
- While test mode is on, alerts from the chat reach only the test list. A message that did not go is
  kept with its reason (for example `blocked`, `test_mode`).
- A new machine is added under Machines first; the chat's "Saves" list then offers it.
- Customer messages sent by the chat use only Admin-made visitor templates. `{notes}` stays empty in
  them and names are cut to letters (D-198).

## Connect Facebook Messenger
A message to the company's Page then runs the same chat as the website and makes the same lead,
with source "Messenger". Meta's screens and rules change: these steps follow its documentation as
read on 26 December 2026 and have not been tried against the real Page.

In order. The portal must already be on its real address with HTTPS.

1. developers.facebook.com: make an app with the "Messenger" use case, in the business portfolio
   that owns the Page. Note the App Secret (App settings, Basic).
2. In the app, connect the Page and generate a Page access token. Do it signed in as a person who is
   an admin of the Page.
3. In the portal, Provider keys: save "Meta app secret", "Facebook Page access token" and "Meta
   webhook verify token" (make up a long random one).
4. On the server set `PROVIDER_MESSENGER=live` in `app.env` and restart `web` and `worker`.
5. In the Meta app, Messenger, webhooks: paste the Callback URL shown under Messenger settings and
   the same verify token. Subscribe the Page to `messages`, `messaging_postbacks`,
   `messaging_referrals`, `message_echoes`, `standby` and `messaging_handovers`.
6. On the Page (Meta Business Suite): turn off automated replies (instant reply, away message, FAQs)
   and Meta Business Agent, or they answer over the portal and the portal goes quiet. Under Page
   settings, Advanced messaging, say that both a bot and people reply.
7. In the portal, Messenger settings: choose "Testers only" and save, then press "Set up the Page's
   menu".
8. Test: write to the Page from your own account, then mark that chat as a tester (Messenger chats,
   owner only; it asks for your password and code) and write again. Finish a chat and check the lead
   and the alerts. Then reply from the Page inbox and check that the portal stays quiet.
9. Before customers can use it, Meta asks for:
   - a public privacy policy page that names Messenger, data deletion instructions, terms of
     service, an app icon (1024x1024) and a category, then the app switched to Live;
   - App Review for `pages_messaging`, `pages_manage_metadata` and `pages_show_list` (it may also
     ask for `business_management`), with a screen recording and one successful call for each
     permission in the 30 days before;
   - Business Verification of the company.
   Meta's pages disagree on whether a business answering only its own Page needs the review. After
   step 8, write to the Page from an account with no role on the app, and look under Messenger
   chats. If that chat never appears, Meta is not passing the message on, so the review is needed.
10. Set Messenger settings to "Everyone who messages the Page". Turning the portal's test mode off
    (the owner's Test mode page) is also needed: while it is on, only testers are answered. It is one
    switch for the whole portal, so email and text messages stop being held back too.

To answer a customer yourself, reply in the Page inbox. The portal then stays quiet with that person
for the hours set in Messenger settings. Messenger lets a business write only within 24 hours of the
customer's last message; after that, call them.

To stop the bot at once: Messenger settings, "Off". Replies not yet sent are dropped too. To delete
what the portal holds about one person: delete them under Messenger chats (Admin), which takes their
transcripts with it, then their lead and contact as usual.

## Provider keys
Admins save the Twilio, Postmark, Turnstile and website-form keys under Provider keys. A saved key
is never shown again. In the database each is encrypted with `FIELD_ENCRYPTION_KEYS`, which is kept
apart from the backups, with a copy offline. Without it the saved keys cannot be read: they would
have to be typed in again.

To change the encryption key:
1. Make one: `uv run python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`.
2. Write it before the old one in `FIELD_ENCRYPTION_KEYS` (the `field_keys` secret file), with a comma
   between them, and restart `web`, `worker` and `worker-bulk`.
3. `manage.py rotate_secrets`. It re-encrypts all keys or, on an error, none.
4. Take the old key out and restart again. Keep it with the offline copy for as long as a backup made
   before step 3 is kept, or that backup's provider keys cannot be read after a restore.

## Import from Towbook by signing in
The page is Import from Towbook, for those who may import. As shipped, `PROVIDER_TOWBOOK=fake`: it
says "Practice mode", asks for no Towbook login, sends nothing and returns made-up people.

To read the real account, only once Towbook has agreed to it in writing:
1. In `app.env` set `PROVIDER_TOWBOOK=live`, then restart `web`, `worker` and `worker-bulk`. On the
   demo server, put that line in `/etc/portal/demo.env` instead and run `ops/demo.sh`: it writes
   `app.env` afresh each time, then applies that file. The demo has no backups, so keep real data
   there only behind a strong password and a second factor.
2. Sign in on the page with your own Towbook user. The portal keeps no password; it keeps the
   signed-in session, encrypted with `FIELD_ENCRYPTION_KEYS`, until the read ends.
3. "Only heavy-equipment rentals" starts unticked: every customer of the dates comes in, motor club
   and cancelled calls included, each tagged by kind. Pick the "Towbook rental" tag to reach only
   those who rent. Ticked, only rentals are read.
4. Check the preview before pressing Import. A row flagged Conflict can be a second person on the
   same phone number (an office or jobsite line). The portal keeps one contact per number, so that
   row's email and problem-customer tag go to the same contact.

A sign-in is tried at most 5 times in 15 minutes and 20 times a day, per person and per Towbook
username. Practice reads can be imported only while test mode is on; what was imported carries the
tag "Practice data".

To turn it off again, set `fake` and restart. If Towbook asks for a captcha or a second code, or
answers in a new shape, the page says so: upload an export file instead.

## Equipment return inspections
- A driver's account is made under Users with the role **Driver** and no other. They sign in at the
  same address and land on the equipment returns pages. They are not asked for a second factor.
- The machines and attachments are typed under "Machine register" and "Attachment register", or
  loaded from a CSV file with the columns `kind,number,model,serial` (kind: `machine` or
  `attachment`; number: the one on the sticker; model: the catalog code, may be empty for an
  attachment). The file holds business data: keep it out of the repository. On the server, with
  `dc` as under "Restore drill":
  `dc run --rm -T web python manage.py load_register /dev/stdin < register.csv`
- Loading again updates what changed and removes nothing. Take a sold or retired unit out of use
  with its "active" box.
- Photos are files in the `media` volume, not in the database dump.

## Tests and checks (what CI runs)
```bash
export DATABASE_URL=postgresql://portal:dev@127.0.0.1:5432/portal
uv run ruff format --check . && uv run ruff check . && uv run lint-imports
uv run python manage.py makemigrations --check --dry-run
uv run pytest -m "not browser"
uv run playwright install --with-deps chromium webkit   # once
DJANGO_ALLOW_ASYNC_UNSAFE=true uv run pytest -m browser --browser chromium --browser webkit
```
Where Playwright's own Chromium cannot be installed, set `PW_CHROMIUM_PATH` to one and pass only
`--browser chromium`.

## Run the container stack on a laptop or in CI
Build both images, then run the smoke test (throwaway secrets, removed at the end):
```bash
docker build -t local/web:dev -f ops/web.Dockerfile .
docker build -t local/db:18.7-2 ops/db
ops/smoke.sh
```
To keep a stack running instead, make `ops/.env` (git-ignored) with `IMAGE=local`, `TAG=dev`,
`SECRETS_DIR=../secrets`, `PORTAL_HOST=localhost`, `BACKUP_BUCKET=unused`; put the five secret files
named in `ops/compose.yaml` in `secrets/`, readable by uids 10001 and 999; copy
`ops/app.env.example` to `ops/app.env`; then
```bash
cd ops && docker compose up -d --wait db
docker compose run --rm web python manage.py migrate
docker compose run --rm web python manage.py createcachetable
docker compose up -d --wait
docker compose run --rm web python manage.py createsuperuser
```

## Release and roll back
The server is set up once, as `ops/gcp.md` says. After that a release is one click.

**Release:** GitHub > Actions > deploy > Run workflow, on `main`, `sha` left empty. It refuses a
commit whose CI run did not pass, builds the images the registry lacks, copies `ops/` to
`/opt/portal` and runs `deploy.sh`: database up, workers stopped, migrations, everything up, Caddy
reloaded. If the new web container is not healthy, a migration fails or a worker does not stay up,
the previous image tag is put back and the run is red. It ends by asking
`https://<portal>/healthz` for `ok`.

**Roll back:** run the same workflow with the full commit id of the release to return to (the
`release ...` lines of `/opt/portal/memory.log`). Migrations are never reversed, so every release
has to run against the next one's schema: add first, remove a release later. If data is damaged, use
a point-in-time restore. GitHub keeps run history for 90 days, so an older commit has no passed run
to show and is refused: run CI on it again from a branch.

**After a release:** `/opt/portal/memory.log` records each container's memory use.

A Procrastinate upgrade has migrations marked `pre` and `post`: stop `web` and both workers for it.

## Backups
| What | When | Where | Kept |
|---|---|---|---|
| WAL: every change | continuously, at most 5 minutes behind | `gs://PROJECT-portal/pg` | 30 days of point-in-time |
| base backup | 03:30 Jacksonville (`portal-backup.timer`) and before every release | same | 30 days |
| dump, encrypted to the owner's key | 07:00 UTC (the worker) | `gs://PROJECT-portal-dumps` | 90 days |

`https://<portal>/healthz/backup` answers only `ok` or `fail`; Google's uptime check mails the owner on
`fail`. The reason is in the web log: `dc logs web | grep healthz/backup` (`dc` as in `ops/gcp.md`
section 9).

| The log says | Do |
|---|---|
| the last attempt to archive WAL failed, or no WAL archived in 20 minutes | `dc logs db` for `barman-cloud-wal-archive`: bucket name, permissions. Nothing is lost while it fails, but the WAL piles up on the disk until it works again |
| no base backup in 26 hours | `journalctl -u portal-backup`, then `sudo systemctl start portal-backup.service` |
| the disk is over 85% full | `df -h`, `docker system df` |

A release takes a base backup first and stops, changing nothing, if that fails. A failed nightly dump
is an error mail to `ADMIN_EMAILS` and does not show in `/healthz/backup`: the monthly drill also
looks at the newest file in the dumps bucket. Do not create tables or other objects in the `portal`
database as the `postgres` superuser: the dump runs as `portal` and would fail on them.

## Restore drill, monthly
Proves that a new machine can be built from the bucket, the registry and Secret Manager alone. Note
the time at the start. The drill machine can read the backups and cannot write them.

**1. The machine,** from a laptop with `P` and `B` set as in `ops/gcp.md`, in a checkout of the
released commit (its `ops/` must name the same database image):
```bash
gcloud iam service-accounts create portal-drill   # the first time only, like the grants below
D="serviceAccount:portal-drill@$P.iam.gserviceaccount.com"
for role in objectViewer legacyBucketReader; do
  gcloud storage buckets add-iam-policy-binding "gs://$B" --member="$D" --role="roles/storage.$role"
done
for role in secretmanager.secretAccessor artifactregistry.reader logging.logWriter; do
  gcloud projects add-iam-policy-binding "$P" --member="$D" --role="roles/$role" --condition=None
done
# Without the portal-web tag: nothing on it is open to the internet.
gcloud compute instances create portal-drill --zone=us-east1-b --machine-type=e2-small \
  --image-family=debian-13 --image-project=debian-cloud --boot-disk-size=30GB \
  --service-account="portal-drill@$P.iam.gserviceaccount.com" --scopes=cloud-platform \
  --metadata=enable-oslogin=TRUE --shielded-secure-boot
gcloud compute scp --recurse ops portal-drill:/tmp/ops --zone=us-east1-b --tunnel-through-iap
gcloud compute ssh portal-drill --zone=us-east1-b --tunnel-through-iap
```

**2. Its settings.** Install Docker as in `ops/gcp.md` section 4 (the apt and `gcloud auth` lines; no
swap or reboot settings), then `sudo cp -r /tmp/ops/. /opt/portal/`. In `/opt/portal` write:

- `.env`: the live server's, with `PORTAL_HOST=localhost` and `PG_ARCHIVE_MODE=off`.
- `release.env`: the live server's (`TAG=...`).
- `app.env`: the live server's, with `PUBLIC_BASE_URL=https://localhost:8443`,
  `ALLOWED_HOSTS=localhost,127.0.0.1`, `PROVIDER_SMS=fake`, `PROVIDER_EMAIL=fake`,
  `FORCE_TEST_MODE=1`, and without the `BACKUP_CHECK` and `DUMP_BUCKET` lines.

**Never start `worker` or `worker-bulk` here**, and never `up -d` without naming services: the copy
holds real keys and queued jobs.

**3. Keys, database, check:**
```bash
sudo /opt/portal/fetch-secrets.sh
cd /opt/portal
dc() { sudo docker compose -f compose.yaml -f compose.prod.yaml --env-file .env --env-file release.env "$@"; }
dc run --rm --no-deps -u postgres --entrypoint restore.sh db portal
dc up -d --wait db
dc run --rm web python manage.py restore_check   # if it says "still replaying", run it again
```
`restore_check` prints the row counts and the age of the newest data, and fails unless the field keys
from Secret Manager open the saved provider keys. (To a moment before some damage instead of the
latest: add the time to the `restore.sh` line, as in `portal "2026-12-24 21:00:00+00"`.) The name after
`restore.sh db` is the live server's `BACKUP_SERVER`.

**4. The offline copy of the field keys** must open them too. Paste it from the password manager:
```bash
sudo install -m 600 -o 10001 /dev/null offline_keys
sudo nano offline_keys
dc run --rm -v "$PWD/offline_keys:/run/offline_keys:ro" \
  -e FIELD_ENCRYPTION_KEYS_FILE=/run/offline_keys web python manage.py restore_check
sudo rm offline_keys
```

**5. Look at it.** `dc up -d web caddy` on the machine; on the laptop
`gcloud compute ssh portal-drill --zone=us-east1-b --tunnel-through-iap -- -L 8443:localhost:443`,
then open `https://localhost:8443` (the certificate warning is expected), sign in and open a contact
or a lead. Also look at the date of the newest file in `gs://$B-dumps`.

**6. Record** a line in the table below, then remove the machine:
```bash
gcloud compute instances delete portal-drill --zone=us-east1-b
```

| date | minutes, start to check | age of newest data | offline keys opened them | by |
|---|---|---|---|---|

## Check a nightly dump, quarterly
On the owner's laptop, not the drill machine: it cannot read the dumps, and the private key stays
offline. In a checkout of the released commit, with `B` set. Everything sensitive goes in one folder
that only you can open, removed at the end.
```bash
docker build -t local/web:dev -f ops/web.Dockerfile .
docker build -t local/db:18.7-2 ops/db
X=$(mktemp -d); mkdir -m 755 "$X/secrets" "$X/files"
gcloud storage ls -l "gs://$B-dumps"                                     # pick the newest .gpg
gcloud storage cp "gs://$B-dumps/NAME.psql.bin.gpg" "$X/files/dump.psql.bin.gpg"
```
Put the offline private key in `$X/files/private.asc` and the offline field keys in
`$X/secrets/field_keys`. Then:
```bash
for n in django_secret_key db_password pg_superuser_password anymail_webhook_secret; do
  openssl rand -hex 32 >"$X/secrets/$n"
done
chmod 644 "$X/secrets/"* "$X/files/"*      # readable inside the containers; $X itself stays private
cp ops/app.env.example ops/app.env          # fake providers, test mode forced
printf 'IMAGE=local\nTAG=dev\nSECRETS_DIR=%s\nPORTAL_HOST=localhost\nBACKUP_BUCKET=unused\n' \
  "$X/secrets" >"$X/env"
dc() { docker compose -p dumpcheck -f ops/compose.yaml --env-file "$X/env" "$@"; }
dc up -d --wait db                          # never the workers
dc run --rm -v "$X/files:/restore:ro" web sh -c 'gpg --batch --import /restore/private.asc &&
  python manage.py dbrestore --decrypt --noinput --input-path /restore/dump.psql.bin.gpg &&
  python manage.py restore_check'           # asks for the key passphrase
dc down -v
rm -rf "$X" ops/app.env
```

## If the server is lost
1. Delete what is left of it (turn deletion protection off first). Make `portal-vm` again with the
   `gcloud compute instances create` command of `ops/gcp.md` section 3 (the address and firewall rules
   are still there, so the DNS does not change), then set it up as section 4 says.
2. Copy `ops/` to `/opt/portal` and write `.env`, `app.env` and `release.env` as on the old server,
   but with **`BACKUP_SERVER=portal2`** (then `portal3`, ...), so that the new WAL stays apart from
   the old. `sudo /opt/portal/fetch-secrets.sh`.
3. With `dc` as above, restore the old server's backups, then start the database:
```bash
dc run --rm --no-deps -u postgres --entrypoint restore.sh db portal
dc run --rm --no-deps -u postgres --entrypoint barman-cloud-check-wal-archive db \
  --cloud-provider google-cloud-storage "gs://$(sed -n 's/^BACKUP_BUCKET=//p' .env)/pg" portal2
dc up -d --wait db
dc run --rm web python manage.py restore_check
```
4. **Before the workers start:** `dc run --rm web python manage.py after_restore` pauses sending and
   drops queued customer messages (they may have gone already). The first workers then read back what
   Twilio and Postmark have. Unpause under Company settings once you have checked.
5. `dc up -d`, then turn the timer on and take a base backup:
```bash
sudo cp systemd/portal-backup.service systemd/portal-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now portal-backup.timer
sudo systemctl start portal-backup.service
```
The daily run prunes only the new name. After 30 days, delete the old name's files by hand, from the
laptop: `gcloud storage rm --recursive "gs://$B/pg/portal"` (the old `BACKUP_SERVER`, never the new).

## Texts, replies and provider reports
Built and tested against stand-ins only; nothing has been tried with a real account. Before
`PROVIDER_SMS=live`:
1. Save under Provider keys: the Twilio account SID, API key SID, API key secret and auth token.
2. Company settings: the two Messaging Service SIDs and the two sending numbers. Offers by text also
   need "marketing texts switched on"; until then the sign-up page does not offer texts. Home, under
   "Still to set up", names what is missing.
3. In Twilio, on **both** Messaging Services: turn on Advanced Opt-Out, set the STOP, HELP and START
   wording, remove YES from the opt-in words (the portal answers YES itself), and set the incoming
   message webhook to `https://<portal>/hooks/twilio/inbound/` (POST). Delivery reports need no
   setting: each message carries its own address.
4. In Postmark, on both message streams, set the Delivery, Bounce, Spam complaint and Subscription
   change webhook to `https://<user>:<password>@<portal>/anymail/postmark/tracking/`, and the inbound
   webhook to the same with `/anymail/postmark/inbound/`. `<user>:<password>` is the content of the
   `anymail_webhook_secret` file. Turn "include raw email" off.

`PUBLIC_BASE_URL` must be exactly the address Twilio posts to, or every post is refused (403).

## ZIP codes
The chat and the delivery zones use the Florida and Georgia ZIP codes of GeoNames (CC BY 4.0).
Download `https://download.geonames.org/export/zip/US.zip`, unzip it, then
`manage.py load_zips US.txt` (on the server: copy `US.txt` into the `web` container first). Loading a
newer file again updates town names and keeps each ZIP's delivery zone.

## Before the first offer email, and the sign-up page

1. In Postmark, check the server has a **Broadcast** message stream and turn on the Delivery, Bounce,
   Spam complaint and Subscription change webhooks for it, as for the other stream.
2. In Company settings set the marketing sender email, the legal company name and the postal address.
3. For replies to come into the portal, set the reply domain in Company settings, point its MX record
   at Postmark's inbound server and give Postmark the inbound webhook address. Leave it empty and
   replies go to the sender's own mailbox, where the portal cannot see them.
4. Publish the offers wording: open it under Consent wording and press "Publish this wording". Then
   print a QR code of
   `https://<portal address>/offers` for the counter.
5. Send a test campaign to the test list first. A test send carries no unsubscribe link; a real one does.

## When somebody is left out of a campaign, or an offer does not go

- The campaign's "Check and send" page lists who is left out and why.
- "Sent a reply that may be asking us to stop": open the reply (Replies, filter "Is it a no?") and
  press "It is not a no" or "Stop messaging them".
- "Asked us to stop on another of their numbers": nothing to do; only they can start again.
- "Waiting for sending hours": it goes by itself from the time shown.
- In test mode only the test list receives anything, confirmations included. Add the number, then
  record the opt-in again.
