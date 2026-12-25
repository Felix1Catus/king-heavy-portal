# Google Cloud set-up

Done once, by someone with Owner rights on the company's project, from a laptop with `gcloud` and a
checkout of this repository. It needs errands X2 (accounts) and X3 (DNS). Nothing here has been run
yet. Spec: platform.md sections 6 and 7.

Set these first; every block below uses them.
```bash
export P=your-project-id                # the Google Cloud project
export B="$P-portal"                    # backup bucket; dumps go to "$B-dumps"
export HOST=portal.example.com          # the portal's name in the company's DNS
export REPO=your-github-user/portal     # the private GitHub repository
```

## 1. Project, accounts, registry, buckets
```bash
gcloud config set project "$P"
gcloud services enable compute.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com iap.googleapis.com iam.googleapis.com iamcredentials.googleapis.com \
  sts.googleapis.com cloudresourcemanager.googleapis.com monitoring.googleapis.com \
  logging.googleapis.com
gcloud iam service-accounts create portal-vm
gcloud iam service-accounts create portal-deploy
gcloud artifacts repositories create portal --repository-format=docker --location=us-east1
for bucket in "$B" "$B-dumps"; do
  gcloud storage buckets create "gs://$bucket" --location=us-central1 \
    --uniform-bucket-level-access --public-access-prevention --soft-delete-duration=30d
done

VM="serviceAccount:portal-vm@$P.iam.gserviceaccount.com"
# legacyBucketReader too: Barman asks whether the bucket exists, which objectAdmin cannot.
for bucket in "$B" "$B-dumps"; do
  for role in objectAdmin legacyBucketReader; do
    gcloud storage buckets add-iam-policy-binding "gs://$bucket" --member="$VM" --role="roles/storage.$role"
  done
done
for role in artifactregistry.reader secretmanager.secretAccessor logging.logWriter; do
  gcloud projects add-iam-policy-binding "$P" --member="$VM" --role="roles/$role" --condition=None
done
# Nightly dumps are deleted after 90 days (and can be recovered for 30 more).
echo '{"rule": [{"action": {"type": "Delete"}, "condition": {"age": 90}}]}' >/tmp/dumps-lifecycle.json
gcloud storage buckets update "gs://$B-dumps" --lifecycle-file=/tmp/dumps-lifecycle.json
```

## 2. Secrets
Make them once. They live in Secret Manager only, never in the database, its backups or git.
```bash
random() { python3 -c 'import secrets; print(secrets.token_urlsafe(48), end="")'; }
random | gcloud secrets create portal-django-secret-key --data-file=-
random | gcloud secrets create portal-db-password --data-file=-
random | gcloud secrets create portal-pg-superuser-password --data-file=-
python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode(), end="")' \
  | gcloud secrets create portal-field-keys --data-file=-
printf 'portal:%s' "$(random)" | gcloud secrets create portal-anymail-webhook-secret --data-file=-
```
**Offline copy, now:** `gcloud secrets versions access latest --secret=portal-field-keys`, into the
owner's password manager. Without these keys the saved provider keys cannot be read after a loss
(contacts and leads are not affected).

## 3. Network and machine
```bash
gcloud compute addresses create portal-ip --region=us-east1
gcloud compute firewall-rules create portal-web --allow=tcp:80,tcp:443,udp:443 --target-tags=portal-web
# SSH only through Identity-Aware Proxy: its address range, and no default rule for everyone.
gcloud compute firewall-rules create portal-iap-ssh --allow=tcp:22 --source-ranges=35.235.240.0/20
gcloud compute firewall-rules delete default-allow-ssh default-allow-rdp
gcloud compute instances create portal-vm --zone=us-east1-b --machine-type=e2-small \
  --image-family=debian-13 --image-project=debian-cloud --boot-disk-size=30GB \
  --boot-disk-type=pd-balanced --address=portal-ip --tags=portal-web \
  --service-account="portal-vm@$P.iam.gserviceaccount.com" --scopes=cloud-platform \
  --metadata=enable-oslogin=TRUE --shielded-secure-boot --deletion-protection
gcloud compute addresses describe portal-ip --region=us-east1 --format='value(address)'
```
**DNS:** add an A record for `$HOST` with the address just printed. If the DNS is at Cloudflare,
set the record to "DNS only": a proxied record would hide every visitor's address from the portal.

## 4. On the machine
`gcloud compute ssh portal-vm --zone=us-east1-b --tunnel-through-iap`, then:
```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
. /etc/os-release
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $VERSION_CODENAME stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin \
  docker-compose-plugin unattended-upgrades
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' \
  | sudo tee /etc/apt/apt.conf.d/20auto-upgrades
# 09:30 UTC: the business is closed, and the nightly backups are over.
printf 'Unattended-Upgrade::Automatic-Reboot "true";\nUnattended-Upgrade::Automatic-Reboot-Time "09:30";\n' \
  | sudo tee /etc/apt/apt.conf.d/52portal-reboot
sudo gcloud auth configure-docker us-east1-docker.pkg.dev --quiet
sudo mkdir -p /opt/portal
```
Docker's own packages are not upgraded by themselves: `sudo apt upgrade` monthly.

### The two settings files
`sudo nano /opt/portal/.env` (read by docker compose):
```
IMAGE=us-east1-docker.pkg.dev/your-project-id/portal
PORTAL_HOST=portal.example.com
BACKUP_BUCKET=your-project-id-portal
BACKUP_SERVER=portal
PG_ARCHIVE_MODE=off
```
Archiving stays `off` until section 9 has checked the bucket.
`sudo nano /opt/portal/app.env` (read by the app). Providers stay `fake` and test mode stays forced
until each is switched on in turn; `FORCE_TEST_MODE=0` is set only once the owner has approved the
first real message.
```
DJANGO_SETTINGS_MODULE=config.settings.prod
DJANGO_SECRET_KEY_FILE=/run/secrets/django_secret_key
FIELD_ENCRYPTION_KEYS_FILE=/run/secrets/field_keys
DB_PASSWORD_FILE=/run/secrets/db_password
ANYMAIL_WEBHOOK_SECRET_FILE=/run/secrets/anymail_webhook_secret
DATABASE_URL=postgresql://portal@db:5432/portal
PUBLIC_BASE_URL=https://portal.example.com
ALLOWED_HOSTS=portal.example.com,127.0.0.1
PROVIDER_SMS=fake
PROVIDER_EMAIL=fake
FORCE_TEST_MODE=1
BACKUP_CHECK=1
DUMP_BUCKET=your-project-id-portal-dumps
BACKUP_GPG_RECIPIENT=the-fingerprint-from-section-7
```

### The secret files
From the laptop, copy the script; on the machine, run it:
```bash
gcloud compute scp ops/fetch-secrets.sh portal-vm:/tmp/ --zone=us-east1-b --tunnel-through-iap
gcloud compute ssh portal-vm --zone=us-east1-b --tunnel-through-iap \
  --command 'sudo install -m 755 /tmp/fetch-secrets.sh /opt/portal/ && sudo /opt/portal/fetch-secrets.sh'
```
Run it again after changing a secret, then restart the containers.

## 5. Check before the first deploy
- SSH: the `gcloud compute ssh ... --tunnel-through-iap` above works, and `nc -vz -w 5 ADDRESS 22`
  from the laptop times out.
- On the machine, `sudo stat -c '%a %u:%g %n' /etc/portal/secrets /etc/portal/secrets/*` shows:
  ```
  700 0:0 /etc/portal/secrets
  400 10001:10001 /etc/portal/secrets/anymail_webhook_secret
  440 10001:999 /etc/portal/secrets/db_password
  400 10001:10001 /etc/portal/secrets/django_secret_key
  400 10001:10001 /etc/portal/secrets/field_keys
  400 999:999 /etc/portal/secrets/pg_superuser_password
  ```
- `systemctl is-active apt-daily-upgrade.timer` answers `active`, and
  `sudo unattended-upgrade --dry-run` ends without an error.

## 6. Releases from GitHub, without a stored key
GitHub signs in as `portal-deploy` through workload identity, only from this repository's `main`.
```bash
gcloud iam workload-identity-pools create github --location=global
gcloud iam workload-identity-pools providers create-oidc github --location=global \
  --workload-identity-pool=github --issuer-uri=https://token.actions.githubusercontent.com \
  --attribute-mapping=google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref \
  --attribute-condition="assertion.repository=='$REPO' && assertion.ref=='refs/heads/main'"
NUMBER=$(gcloud projects describe "$P" --format='value(projectNumber)')
DEPLOY="portal-deploy@$P.iam.gserviceaccount.com"
gcloud iam service-accounts add-iam-policy-binding "$DEPLOY" --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/$NUMBER/locations/global/workloadIdentityPools/github/attribute.repository/$REPO"
for role in artifactregistry.writer compute.viewer compute.osAdminLogin iap.tunnelResourceAccessor; do
  gcloud projects add-iam-policy-binding "$P" --member="serviceAccount:$DEPLOY" --role="roles/$role" --condition=None
done
gcloud iam service-accounts add-iam-policy-binding "portal-vm@$P.iam.gserviceaccount.com" \
  --member="serviceAccount:$DEPLOY" --role=roles/iam.serviceAccountUser

# The repository's variables (Settings > Secrets and variables > Actions > Variables).
gh variable set GCP_PROJECT --repo "$REPO" --body "$P"
gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER --repo "$REPO" \
  --body "projects/$NUMBER/locations/global/workloadIdentityPools/github/providers/github"
gh variable set GCP_DEPLOY_SERVICE_ACCOUNT --repo "$REPO" --body "$DEPLOY"
gh variable set PORTAL_HOST --repo "$REPO" --body "$HOST"
```
Keep ten images of each name in the registry, so that a rollback finds its image. Run it with
`--dry-run` first, read what it would delete, then again without.
```bash
cat >/tmp/cleanup.json <<'JSON'
[
  {"name": "keep-ten", "action": {"type": "Keep"}, "mostRecentVersions": {"keepCount": 10}},
  {"name": "delete-old", "action": {"type": "Delete"}, "condition": {"tagState": "any", "olderThan": "30d"}}
]
JSON
gcloud artifacts repositories set-cleanup-policies portal --location=us-east1 \
  --policy=/tmp/cleanup.json --dry-run
```

## 7. The backup key, before the first release (errand X10)
The server encrypts each nightly dump to this key and cannot read it back. Make it on the owner's
laptop, never on the server, and give it a passphrase:
```bash
gpg --quick-generate-key "Portal backups <owner@example.com>" default default never
gpg --with-colons --list-keys "Portal backups" | awk -F: '/^fpr:/{print $10; exit}'  # the fingerprint
gpg --armor --export "Portal backups" >ops/backup-public.asc    # commit this file
K=$(mktemp -d)   # only you can open it, and it is outside the checkout
gpg --armor --export-secret-keys "Portal backups" >"$K/portal-backup-PRIVATE.asc"
echo "$K"
```
`never` matters: gpg would otherwise let the key expire after about three years, and from that day no
dump could be made. Keep `portal-backup-PRIVATE.asc` and the passphrase in two places away from the
server (password manager, a drive in a safe), then delete the loose copy with `rm -rf "$K"`. Without
them the dumps cannot be read. Commit `ops/backup-public.asc` to `main` (the image imports it) and
put the fingerprint in `app.env` as `BACKUP_GPG_RECIPIENT`.

## 8. First release
Run the `deploy` workflow (RUNBOOK, "Release and roll back"). Then, on the machine, make the owner's
login:
```bash
cd /opt/portal
sudo docker compose -f compose.yaml -f compose.prod.yaml --env-file .env --env-file release.env \
  run --rm web python manage.py createsuperuser
```

## 9. Turn the backups on, right after the first release
On the machine:
```bash
cd /opt/portal
dc() { sudo docker compose -f compose.yaml -f compose.prod.yaml --env-file .env --env-file release.env "$@"; }
B=$(sed -n 's/^BACKUP_BUCKET=//p' .env)
# Once, before anything is archived: it fails if the destination already holds another server's WAL.
dc run --rm --no-deps -u postgres --entrypoint barman-cloud-check-wal-archive db \
  --cloud-provider google-cloud-storage "gs://$B/pg" portal
sudo sed -i 's/^PG_ARCHIVE_MODE=off/PG_ARCHIVE_MODE=on/' .env
dc up -d --wait db
sudo systemctl start portal-backup.service   # the first base backup; it must end without an error
dc exec -u postgres db barman-cloud-backup-list --cloud-provider google-cloud-storage "gs://$B/pg" portal
dc run --rm web python manage.py dbbackup --encrypt --noinput   # the first dump
```
Ten minutes later, all of these are true:
```bash
dc exec -T -u postgres db psql -Atc "select last_archived_time, last_failed_time from pg_stat_archiver"
systemctl list-timers portal-backup.timer    # next run 03:30 America/New_York
curl -s "https://$(sed -n 's/^PORTAL_HOST=//p' .env)/healthz/backup"; echo   # ok
```
On the laptop, open the dump with the private key, outside the checkout: it holds every customer.
```bash
gcloud storage ls -l "gs://$B-dumps"
T=$(mktemp -d)
gcloud storage cp "gs://$B-dumps/NAME.psql.bin.gpg" "$T/dump.gpg"
gpg --decrypt "$T/dump.gpg" >"$T/dump.bin" && head -c 5 "$T/dump.bin"; echo    # PGDMP
rm -rf "$T"
```

### Watching from outside, and one test of the alarm
From the laptop:
```bash
gcloud monitoring uptime create portal-health --resource-type=uptime-url \
  --resource-labels=host="$HOST",project_id="$P" --protocol=https --path=/healthz --period=5
gcloud monitoring uptime create portal-health-backup --resource-type=uptime-url \
  --resource-labels=host="$HOST",project_id="$P" --protocol=https --path=/healthz/backup --period=5
```
In the console (Monitoring > Uptime checks) add an alert policy to each, with an email channel to the
owner. Google sends these itself, so they arrive when the portal or its mail provider is down.

Then break archiving once, on the machine, to see the email come:
```bash
sudo cp .env .env.good
sudo sed -i 's/^BACKUP_BUCKET=.*/BACKUP_BUCKET=no-such-bucket-portal-test/' .env
dc up -d --wait db
dc exec -T -u postgres db psql -c "select pg_logical_emit_message(true, 'test', 'x'); select pg_switch_wal()"
# Within a few minutes /healthz/backup says fail and the alert email arrives. Then put it back:
sudo mv .env.good .env
dc up -d --wait db
```
The WAL written meanwhile is sent once the bucket is right again.
