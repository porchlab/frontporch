# Family call history

Parents open **Call log** for incoming, outgoing, and blocked attempts involving
family phones. Filters cover phone, local date range, direction, and outcome.
The default is the last 14 calendar days, including today in the family's time
zone. Time-period presets include today, yesterday, the last 7/14/30 days, this
month, last month, all retained history, and a custom date range. Custom dates
appear when selected; either boundary may be left open. Clear filters restores
the two-week default. Date presets never extend the retention window.
Times use the family's time zone, including daylight-saving offsets. Calls are
ordered newest first and paginated in groups of 25. Each household sees one view
of a direct call; a call between household phones includes both directions.
Simultaneous ring targets appear together, including phones that did not answer.
The outcome describes the conversation, not each handset's individual response.

Phone, person and approved contact labels are snapshots of the generated route.
Renaming or unregistering a phone does not relabel old calls; another family that
registers that hardware cannot inherit its history. Removed guardians lose access
immediately. A deleted family's database history is deleted with the family.

The default retention is **90 days**. Set `CALL_LOG_RETENTION_DAYS` consistently
on the importer and both portal processes to change it. Records outside that
window are hidden even if ingestion is unavailable; the worker purges expired
records on each pass. Phone removal preserves retained history. Calls made before
capture was enabled require a private, evidence-backed recovery; there is no
automatic historical lookup.

## What is captured

- Approved internal and external calls: the generated route captures permitted
  names, family ownership and the phones involved before dialing. External labels
  are private to each family; unavailable labels read “Approved caller.”
- Blocked attempts: known source phones, quiet-hours rejections and unknown
  callers to a family-owned inbound number appear as **Blocked**, with **Caller
  details hidden**. No other party's name, number or internal identifier appears.
  Rejected traffic with neither an authenticated family phone nor a family-owned
  inbound number cannot be assigned to a family and is excluded.
- Conferences: each member's participation or invitation has its own entry,
  showing the group name and that member's phones. Connected time describes that
  participation, including time spent alone in the group. It does not claim that
  every invited child answered or expose an attendee list.
- Service/echo calls are excluded. There is no audio, transcription, live view,
  export, or notification feature.

Django stores a family-scoped snapshot and normalized outcomes. CEL records for
the initiating channel supply bridge enter/exit intervals and final hangup data.
Ringing and inbound menu prompts are excluded from connected time. Missing bridge
or completion evidence stays **Incomplete information**, never guessed as answered.
Delayed events recompute the outcome without creating duplicate entries. Unfinished
calls appear as incomplete after one hour, rather than exposing a live call feed.

## Enable capture and ingestion

This is an opt-in deployment addition. Use the same reviewed application and PBX
release; migrate through the existing web startup before starting the worker.
Add `compose.call-log.yaml` after the base Compose files. For production images,
also add `compose.call-log.registry.yaml` after the registry overlay so the worker
uses the same validated Django image digest. Never build or use an unverified tag
in the production receiver.

The overlay supplies the dedicated CEL configuration and runs one `call-log`
worker. It adds no public endpoint, SIP exposure, AMI privilege, host networking,
or Docker socket. The worker runs as UID 1000/GID 999, matching the pinned Asterisk
image, and has write access only to the dedicated event spool under
`ASTERISK_LOG_DIR/cel-custom`. PBX startup creates that directory as its own user,
mode 0700. The web/portal containers do not receive the spool mount.

The guarded receiver supports the host-owned `CALL_LOG_ENABLED=1` setting.
Install a reviewed copy of `deploy/automation/receive.sh` outside the checkout
before setting it in the private host `config.sh`. The repository never overwrites
the installed receiver automatically. Enable it only after preparing the private
spool and reviewing the CEL configuration. The flag is not accepted from SSH or
the application environment.

When enabled, all receiver modes add both overlays, pull the worker using the
validated web image digest before migrations, and start it after web readiness
and PBX configuration reload. Deployment waits for the worker health check and
verifies a successful ingestion pass within the last minute. Pull, startup and
health failures preserve the existing operator recovery latch. The worker updates
with each application release. Merely starting it manually leaves future image
updates dependent on installing and enabling the reviewed receiver.

After restarting Asterisk with the overlay, verify privately:

```sh
docker compose <deployment overlays> exec -T asterisk asterisk -rx 'cel show status'
docker compose <deployment overlays> exec -T asterisk asterisk -rx 'module show like cel_custom'
docker compose <deployment overlays> up -d --no-build --pull never --no-deps --wait call-log
```

`cel show status` must show enabled logging, USER_DEFINED, BRIDGE_ENTER,
BRIDGE_EXIT, HANGUP, CHAN_END and the CEL Custom CSV subscriber. Preserve any
pre-existing reporting configuration deliberately; the overlay replaces these
two CEL configuration files. Regenerate/reload the FrontPorch dialplan using the
existing deployment flow.

## Delivery, privacy and recovery

The worker polls every five seconds; ordinary completed calls should appear
within ten seconds. A backlog can take longer. A portal status message appears
when the worker has not caught up successfully for one minute. The importer
checkpoints each complete tab-separated row in the same database transaction as its data.
Restarting replays safely. Partial final rows wait for completion; malformed rows
stop ingestion without printing private payloads. Inspect and repair those files
only in the private deployment, then restart the worker.

CEL custom opens and closes its file for each event. The worker rotates the
active spool by atomic rename daily, and reads both active and rotated files.
Do not use copy-truncate or compress the spool. Rotated files are removed after
seven days of inactivity (or the shorter configured history window); daily
rotation means a raw event may remain for up to eight days. Recover an ingestion
outage within that window. Database retention remains 90 days. Inode plus first-row
identity distinguishes replaced files, and event fingerprints suppress replay.
Run only one worker for each spool/source identity.

The spool is private operational data: it contains encoded route snapshots and
CEL extra data, which can include channel identifiers. Encoding is not encryption.
Family deletion immediately removes portal/database history; transient spool
copies expire with spool rotation and are not reimported for a deleted family.
Backups follow the deployment's backup expiry policy. Never include real events,
call history, generated dialplans or database snapshots in GitHub artifacts.

## Recovering historical calls

`recover_call_log` accepts a private JSON manifest prepared and reviewed by an
operator. It does not parse arbitrary console logs or use today's phone assignment
to infer historical ownership. Retain the source excerpts and attribution evidence
outside the checkout, owner-readable only. Verify family ownership at the call time
from a contemporaneous snapshot or unchanged ownership records. Omit any call whose
family cannot be established. Never import service/test calls.

Use a stable SHA-256 `source_id` for the PBX instance/recording epoch and a stable
SHA-256 `record_id` for each logical call (each conference participation separately).
Do not use an export filename or file checksum as the identity: overlapping exports
must reuse these IDs. `evidence_sha256` fingerprints the supporting private evidence.
Only recover the pre-capture interval; records already captured by CEL must be
excluded manually because console channel IDs cannot be reliably matched to CEL
unique IDs. The separate recovery namespace prevents overwriting live records,
not semantic duplicates from incorrectly identified inputs.

The manifest has `version: 1`, `source_id`, `attribution_reviewed: true` and a
`calls` array. Each call supplies:

- `record_id`, `evidence_sha256`, zoned ISO `started_at`, and `ended_at` (or null).
- `outcome`: answered, unanswered, busy, failed, blocked, or incomplete.
- `duration_seconds`: measured connected time for answered calls, zero for proven
  non-connected outcomes, and null for incomplete evidence.
- `views`: historical snapshots with `family_id`, `kind` (call, conference, blocked),
  `counterpart`, and `phones`. Each phone has `key` (e.g. `device:101`), `name`,
  `person`, and incoming/outgoing `direction`. Use only historically authorized
  labels; blocked counterparts must be exactly `Caller details hidden`.

An answer line alone cannot establish the complete connected interval. Missing
bridge or completion evidence must remain incomplete, with no guessed duration.
A known incomplete call may have an observed end time, or null if it is unknown.
The operator attestation is required; validation cannot prove that a label, ownership
claim or outcome faithfully represents the original evidence.

After taking a private database backup, validate on the deployed reviewed release:

```sh
python manage.py recover_call_log /private/recovery.json
python manage.py recover_call_log /private/recovery.json --apply
```

The default dry run exercises the same database constraints and rolls back all
writes. The explicit apply is atomic for the whole batch. Identical replay is a
no-op; a changed snapshot for the same identity rejects the batch rather than
rewriting history. Missing families reject new imports; replay cannot recreate a
deleted family's entries. Removed phones can retain their verified snapshots.
Calls outside the configured retention window are skipped. Recovery fingerprints
expire with that same call date. The command prints counts only, never private
labels, paths or evidence. Keep the manifest and evidence under the same private
retention/deletion policy as operational call-history backups.

## Validation

Run the ingestion/access tests and the opt-in disposable PBX test:

```sh
uv run --frozen python manage.py test directory.tests.test_call_log directory.tests.test_call_log_recovery directory.tests.asterisk.test_call_history --noinput
FRONTPORCH_PBX_TEST=1 uv run --frozen python manage.py test directory.tests.test_call_log_pbx --noinput
```

The PBX test covers maximum-length Unicode labels, answered/busy/failed/unanswered
calls, unknown destinations, quiet-hours blocks and conference participation.
It uses the locally built `frontporch-asterisk:registration-test` image,
no network, fictional endpoints, and actual CEL records from Local-channel calls.
Before production acceptance, place authorized incoming/outgoing and group calls
on pilot phones, allow one to go unanswered, and test a blocked attempt. Confirm
family isolation, timing and blocked-detail hiding in the portal. Physical handset
or provider acceptance is separate from the disposable PBX test.

References: [Asterisk CEL specification](https://docs.asterisk.org/Configuration/Reporting/Channel-Event-Logging-CEL/CEL-Specification/),
[CELGenUserEvent](https://docs.asterisk.org/Asterisk_22_Documentation/API_Documentation/Dialplan_Applications/CELGenUserEvent/),
[certified CEL custom backend](https://github.com/asterisk/asterisk/blob/certified/22.8/cel/cel_custom.c).
