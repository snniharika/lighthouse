# Fluent Bit: Linux SSH authentication events

Fluent Bit runs on the Linux host and reads the systemd journal. A Lua filter
keeps only recognizable OpenSSH authentication/session messages, normalizes
them to Lighthouse's existing event fields, and retains the full original log
line in event metadata. The HTTP output sends JSON batches to the existing
`POST /events/ingest` API. Lighthouse stores them with its normal event and
transactional outbox workflow; Celery detection, alerting, Elasticsearch, and
user-specific WebSocket publication remain unchanged.

The host installation is intentional. It reads journald directly without
mounting host logs or the journal socket into a privileged container. On this
Compose setup, the API publishes port 8000 on host loopback, so the host
collector reaches it at `127.0.0.1:8000` (not container `localhost`).

## What is collected

The systemd input filters `_SYSTEMD_UNIT=ssh.service` and
`_SYSTEMD_UNIT=sshd.service`, which covers common Ubuntu and OpenSSH unit
names. It does not tail `/var/log/auth.log`; that file may not exist when
rsyslog is absent or not configured. The journal must be enabled and readable
by the collector service account. Ubuntu's SSH server is optional; when it is
installed, its journal records are collected.

The Lua filter recognizes these OpenSSH message patterns:

| Log message | Lighthouse event |
|---|---|
| `Failed ... for [invalid user] USER from ADDRESS port PORT` | `failed_login`, `HIGH`, authentication failure |
| `Invalid user USER from ADDRESS port PORT` | `ssh_invalid_user`, `HIGH`, authentication failure |
| `Accepted ... for USER from ADDRESS port PORT` | `successful_login`, `MEDIUM`, authentication success |
| `pam_unix(sshd:session): session opened/closed for user USER` | `ssh_session_opened` / `ssh_session_closed`, `LOW` |

Unrecognized messages, records without a message, and records without a
hostname are dropped by the filter rather than mislabeled as SSH failures.
When the message has no source address, its source falls back to the journal
hostname; the username, source IP, and port are omitted unless parsed. The
record metadata contains `event_category`, `event_type`, `outcome`, `hostname`,
`process` when present, parsed `username`/`source_ip`/`source_port` when
present, and `original_message`.

The existing ingestion request shape is retained and extended only with
optional values:

```json
{
  "source": "198.51.100.42",
  "severity": "HIGH",
  "message": "failed_login",
  "timestamp": "2026-12-30T12:00:00Z",
  "metadata": {
    "event_category": "authentication",
    "event_type": "ssh_authentication_failure",
    "outcome": "failure",
    "hostname": "linux-host",
    "process": "sshd",
    "username": "invalid-user",
    "source_ip": "198.51.100.42",
    "source_port": 50522,
    "original_message": "Failed password for invalid user invalid-user from 198.51.100.42 port 50522 ssh2"
  },
  "idempotency_key": "linux-host:<systemd-journal-cursor>"
}
```

`source`, `severity` (`LOW`, `MEDIUM`, `HIGH`, or `CRITICAL`), and `message`
are the original required fields. `timestamp` must include a timezone;
`metadata` and `idempotency_key` are optional. The endpoint accepts one event
or an atomically validated batch of 1-100 events. The collector does not send
a tenant/user ID.

The current brute-force rule counts only events whose message is exactly
`failed_login`. The `Invalid user` notice is kept as a separate event type so
that a single SSH attempt's notice does not count as an extra failed login.
The existing rule alerts when ten failed-login events from one source occur
within 60 seconds for the same Lighthouse account. Do not generate that many
test failures on a real account or host.

## Prerequisites

- Lighthouse's existing Docker Compose stack running on the same host, with
  the API published on `127.0.0.1:8000`.
- Ubuntu 24.04 or another systemd Linux host, with a readable system journal.
- A Lighthouse account dedicated to this collector (recommended).
- Fluent Bit installed on the host using the
  [official Linux installation instructions](https://docs.fluentbit.io/manual/installation/linux/ubuntu).

Check the source before setup:

```bash
systemctl is-active systemd-journald
journalctl --no-pager -n 5
systemctl status ssh.service sshd.service --no-pager
journalctl -u ssh.service -u sshd.service --no-pager -n 10
```

`systemctl status` may report that neither SSH service is installed. That is
not an issue for configuring Lighthouse, but no SSH events will exist until a
server is available. If desired, install OpenSSH Server only after reviewing
the safety steps below.

## Configure Lighthouse collector identity

Create a dedicated account through the existing registration flow. Keep its
password local; never place it in a repository file or chat. For example, use
Swagger UI at <http://localhost:8000/docs> or the existing `/auth/register`
endpoint. Record the returned account `id`.

Generate a separate, long-lived collector secret locally:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Edit the local, git-ignored `.env` and set both values:

```dotenv
FLUENT_BIT_INGEST_TOKEN=<paste-the-local-generated-token>
FLUENT_BIT_INGEST_USER_ID=<dedicated-account-id>
```

The token must be at least 32 bytes. Recreate the API container so it loads
the new environment, and verify that Lighthouse is ready:

```bash
docker compose up -d --force-recreate api
docker compose exec api alembic upgrade head
curl --fail --silent --show-error http://127.0.0.1:8000/health/ready
```

The API rejects a partially configured credential pair at startup. The
collector token grants event submission only; the fixed account ID is loaded
server-side. A `user_id` included in a request body is ignored and cannot
select another tenant. The same account owns its events, alerts, search
results, and WebSocket publications.

## Install and configure Fluent Bit

Install the official Fluent Bit package for your Ubuntu release using its
official repository instructions. Then install the repository's config and
Lua filter:

```bash
sudo install -d -m 0755 /etc/fluent-bit
sudo install -m 0644 fluent-bit/fluent-bit.conf /etc/fluent-bit/fluent-bit.conf
sudo install -m 0644 fluent-bit/lighthouse-auth.lua /etc/fluent-bit/lighthouse-auth.lua
```

Create a root-readable environment file for the collector only. Do not source
the whole Lighthouse `.env` into Fluent Bit; it contains unrelated service
credentials. This file must contain the same token configured in Lighthouse:

```bash
sudo install -m 0600 /dev/null /etc/fluent-bit/lighthouse.env
sudoedit /etc/fluent-bit/lighthouse.env
```

Enter these lines in the editor, filling in the local token:

```dotenv
LIGHTHOUSE_API_HOST=127.0.0.1
LIGHTHOUSE_API_PORT=8000
FLUENT_BIT_INGEST_TOKEN=<same-local-token-as-in-Lighthouse-.env>
```

Use the systemd service that ships with the Fluent Bit package. Inspect it
before changing privileges:

```bash
systemctl cat fluent-bit
id fluent-bit
```

The service needs journal read access and write access to Fluent Bit's
persistent data directory. Prefer the package's `fluent-bit` service account
plus the `systemd-journal` supplementary group over running as root. If that
account exists, add it to the journal-reader group, create the state directory
with matching ownership, and restart the service after the change:

```bash
sudo usermod -aG systemd-journal fluent-bit
sudo install -d -o fluent-bit -g fluent-bit -m 0750 /var/lib/fluent-bit
```

If the packaged service has a different account, adjust the ownership and
group to match its `User=` and `Group=` settings. Do not grant the service
write access to the journal or application files.

Add a systemd drop-in to load only the collector environment and point the
unit at the installed config:

```bash
sudo systemctl edit fluent-bit
```

Add:

```ini
[Service]
EnvironmentFile=/etc/fluent-bit/lighthouse.env
ExecStart=
ExecStart=/opt/fluent-bit/bin/fluent-bit -c /etc/fluent-bit/fluent-bit.conf
```

Check `systemctl cat fluent-bit` for the installed binary path; some packages
use `/usr/bin/fluent-bit`, so use that path in `ExecStart` if applicable. Then
reload systemd and validate the config using the installed binary's dry-run
mode if supported:

```bash
sudo systemctl daemon-reload
sudo /opt/fluent-bit/bin/fluent-bit --dry-run -c /etc/fluent-bit/fluent-bit.conf
```

If that Fluent Bit build does not support `--dry-run`, run the service and
inspect its startup errors with `journalctl -u fluent-bit`.

## Start the Lighthouse stack and collector

From the Lighthouse repository root:

```bash
docker compose up --build -d
docker compose exec api alembic upgrade head
curl --fail --silent --show-error http://127.0.0.1:8000/health/ready
sudo systemctl enable --now fluent-bit
sudo systemctl status fluent-bit --no-pager
```

The journal input uses `Read_From_Tail On` for the initial start, so it avoids
replaying all historical system logs. It stores a systemd journal cursor in
`/var/lib/fluent-bit/lighthouse-systemd.db`; subsequent starts resume from
that cursor. Fluent Bit filesystem buffering is also stored under
`/var/lib/fluent-bit/storage`.

## Safe local SSH end-to-end check

First check the current service and listeners. If you already administer this
machine over SSH, do not change SSH configuration or restart the daemon from
that remote session.

```bash
systemctl is-active ssh.service
ss -ltn '( sport = :22 )'
journalctl -u ssh.service -u sshd.service --since '5 minutes ago' --no-pager
```

If OpenSSH Server is absent, install it only if local SSH testing is desired.
Before installing it, add a loopback-only drop-in so the package's initial
service start cannot bind an external interface:

```bash
sudo install -d -m 0755 /etc/ssh/sshd_config.d
sudoedit /etc/ssh/sshd_config.d/00-lighthouse-local-test.conf
```

Enter the following settings:

```text
ListenAddress 127.0.0.1
PubkeyAuthentication yes
PasswordAuthentication no
PermitRootLogin no
```

Then install the server:

```bash
sudo apt update
sudo apt install openssh-server
```

Validate the SSH configuration before enabling the service:

```bash
sudo sshd -t
sudo sshd -T | grep -E '^(listenaddress|passwordauthentication) '
```

Confirm `sshd -T` lists only `127.0.0.1:22` and
`passwordauthentication no`. If those effective settings are not present, do
not start the service; preserve the machine's existing SSH configuration.
Only after confirming the effective configuration, start it:

```bash
sudo systemctl enable --now ssh.service
ss -ltn '( sport = :22 )'
```

Confirm `ss` shows only `127.0.0.1:22`; stop the service immediately if it is
listening on another interface. If the machine has pre-existing SSH settings,
preserve them and skip the local-server setup rather than overriding them. SSH
changes can disrupt a remote administrator's connection.

Generate a throwaway key locally and one failed public-key attempt using a
deliberately nonexistent username. This produces SSH authentication activity
without trying a real account password:

```bash
ssh-keygen -q -t ed25519 -N '' -f /tmp/lighthouse-auth-test-key
if ssh -o PreferredAuthentications=publickey -o PasswordAuthentication=no \
    -o IdentitiesOnly=yes -i /tmp/lighthouse-auth-test-key \
    no-such-lighthouse-test-user@127.0.0.1; then
  echo "Unexpected SSH authentication success"
else
  echo "Expected authentication failure"
fi
rm -f /tmp/lighthouse-auth-test-key /tmp/lighthouse-auth-test-key.pub
```

The expected attempt fails. The `Invalid user` and `Failed publickey` records,
when emitted by the installed OpenSSH version, are distinct normalized events.
Then, if your current local account has a
configured key in `~/.ssh/authorized_keys`, perform a successful loopback SSH
login using that key:

```bash
ssh -o PreferredAuthentications=publickey -o PasswordAuthentication=no \
  "$USER"@127.0.0.1 'true'
```

Do not enable password authentication for this test or repeatedly submit
failed credentials. If there is no usable local SSH key, skip the successful
login test; successful event normalization can still be tested with the
automated test suite.

Verify each stage rather than relying on service startup alone:

```bash
# Source: the event(s) should appear in journald.
journalctl -u ssh.service -u sshd.service --since '5 minutes ago' --no-pager

# Collector: check startup, permission, and HTTP output errors.
sudo journalctl -u fluent-bit --since '5 minutes ago' --no-pager

# API: confirm readiness, then inspect the dedicated owner's event list.
curl --fail --silent --show-error http://127.0.0.1:8000/health/ready
```

Log in to Lighthouse as the dedicated collector account and inspect its
`/events` list and `/events/search` results in the frontend. The stored event
must have the loopback SSH record's timestamp, source address (if parsed),
`metadata.hostname`, `metadata.event_type`, and exact
`metadata.original_message`. It should be searchable after asynchronous
processing completes. A single failure will not trigger the existing
brute-force rule. Alert generation from this rule requires ten failed-login
events from the same source in the same 60-second window and is intentionally
not recommended for testing on a real machine.

For an authorized threshold test, use a disposable test instance and account
in a controlled local environment. Do not generate ten failed attempts on a
real account or a host with lockout/ban controls.

## Delivery, buffering, and limitations

- Fluent Bit batches JSON records and retries failed HTTP output indefinitely.
  The input is filesystem-buffered with a 20 MiB memory limit and a 1 GiB
  output storage cap. Keep `/var/lib/fluent-bit` on persistent storage with
  sufficient free space.
- The journal cursor database and filesystem chunks survive Fluent Bit
  restarts. During API outages, backlog accumulates; if the output storage cap
  is reached, Fluent Bit discards the oldest queued chunks to make room for
  new data. Those records can be lost even if journald still retains them,
  because the collector cursor may already have advanced. This is not a
  guarantee of lossless delivery. Monitor free disk and collector/API logs.
- Each journal record's hostname-prefixed cursor is the Lighthouse idempotency
  key scoped to the server-configured owner. Retrying the same record does not
  create another PostgreSQL event or outbox intent. If no cursor is available
  or the prefixed key exceeds the API's 255-character limit, no key is
  fabricated and retry delivery may duplicate that event.
- This protects ingress from retry duplicates only. Existing outbox and
  external Redis/WebSocket delivery guarantees and failure modes remain as
  documented in the architecture guide; Lighthouse does not claim
  exactly-once processing.
- `EVENT_INGEST_RATE_LIMIT_PER_MINUTE` is IP-based. A batch uses one request,
  but normal limits still apply.
- Metadata is persisted and included in event responses, event publication,
  and Elasticsearch documents. Treat access to event records and logs as
  sensitive: original messages and usernames may contain sensitive operational
  data. They are not placed in Prometheus labels.
- The dedicated token is long-lived and plaintext in the API's `.env` and the
  root-readable Fluent Bit environment file. Protect both files, restrict the
  collector host/API network path, rotate both copies together, and use HTTPS
  if forwarding beyond loopback. For a remote endpoint, enable Fluent Bit HTTP
  output `TLS On` and `TLS.Verify On` and configure the required CA trust
  before replacing the loopback destination. Do not expose the token in
  command-line arguments or logs.
- The host service account needs journal read access. Membership in
  `systemd-journal` is broad host log access; the Fluent Bit unit filter limits
  what this configuration forwards, but does not make that account a
  per-file/SSH-only reader. Run it only on a trusted host and protect its
  service account and state directory.
- Only systemd journal input is configured. Systems without systemd journald,
  or logs attributed to a different unit, need a separately reviewed input
  configuration. `/var/log/auth.log` tailing is not configured.
- The current rules compare normalized `message` values and source IPs;
  broader SSH-specific analytics are outside this integration.

## Troubleshooting

| Symptom | Check |
|---|---|
| Fluent Bit cannot start | `sudo journalctl -u fluent-bit -n 100 --no-pager`; check config path, plugin availability, and dry-run output |
| No matching input | Check `journalctl -u ssh.service -u sshd.service`; confirm `_SYSTEMD_UNIT` and the Lua message patterns |
| Journal permission denied | Check the service's `User=`/`Group=`, `id fluent-bit`, journal group membership, and restart after group changes |
| HTTP 401 | Ensure the API and `/etc/fluent-bit/lighthouse.env` have the exact same token, and the API has both token and owner ID configured |
| HTTP 422 | Inspect the sanitized API response; supported output records require `source`, `severity`, and `message`, and timestamps must include a timezone |
| API connection refused | Confirm `docker compose ps`, API readiness, and host endpoint `127.0.0.1:8000`; do not use container-local `localhost` from a container |
| Event stored but no alert | Check event message is `failed_login`, source address matches, and the existing ten-attempt/60-second threshold is met |
| Backlog/disk growth | Check `df -h /var/lib/fluent-bit`, API health, and Fluent Bit HTTP retry logs; ensure journald retention covers the outage |

## Stop or remove

Stop collection without deleting buffered records:

```bash
sudo systemctl disable --now fluent-bit
```

To remove the integration, stop the service, remove the drop-in and installed
configuration, and delete the collector environment file. Delete the persistent
cursor and buffer directory only if you intentionally want to discard any
unsent events:

```bash
sudo systemctl disable --now fluent-bit
sudo rm -f /etc/systemd/system/fluent-bit.service.d/override.conf
sudo rm -f /etc/fluent-bit/fluent-bit.conf \
  /etc/fluent-bit/lighthouse-auth.lua \
  /etc/fluent-bit/lighthouse.env
sudo systemctl daemon-reload
```

The API collector credential can be revoked by removing both
`FLUENT_BIT_INGEST_TOKEN` and `FLUENT_BIT_INGEST_USER_ID` from `.env` and
recreating the API container. Remove `/var/lib/fluent-bit` only after deciding
that deleting its persisted buffer is acceptable. The database migration is
backward-compatible for existing producers; downgrading it deletes event
metadata and idempotency keys.
