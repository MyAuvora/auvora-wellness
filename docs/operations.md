# Wellness CRM operations runbook

This runbook covers the minimum production controls for Auvora Wellness CRM.
Provider-specific deployment, PostgreSQL, Clerk, Stripe, email, and SMS changes
still require their separate approval gates.

## Production gate

Before exposing customer data or credentials:

- Set `ENVIRONMENT=production`.
- Use PostgreSQL with separate `DATABASE_URL` runtime and
  `MIGRATION_DATABASE_URL` schema-owner roles.
- Provision a dedicated backup role with `BYPASSRLS`, `CONNECT`, and read-only
  access to the application schema. Store its URL only as
  `BACKUP_DATABASE_URL` in the backup worker; never expose it to the API service.
- Set `ALLOW_DEVELOPMENT_IDENTITY=false`.
- Set `CLERK_ISSUER` and `CLERK_AUDIENCE`.
- Set `ALLOWED_ORIGINS` to comma-separated HTTPS origins without wildcards.
- Set `ALLOWED_HOSTS` to the exact API hostnames without a global wildcard.
- Store every credential in the deployment provider's encrypted secret store.
- Enable managed PostgreSQL encryption, point-in-time recovery, automated
  snapshots, and deletion protection.
- Restrict database ingress to the application, migration job, and backup job.
- Terminate TLS at the deployment platform and redirect HTTP to HTTPS.
- Run the backend image on port 8000 and the unprivileged frontend image on
  port 8080 with read-only filesystems, dropped capabilities, and
  `no-new-privileges`.

The API refuses to start when these production invariants are not satisfied.

## Health and monitoring

Use the endpoints for different purposes:

- `GET /health/live`: process liveness only; it does not touch PostgreSQL.
- `GET /health/ready`: deployment and traffic readiness; returns `503` when
  PostgreSQL cannot execute a probe.
- `GET /health`: backward-compatible readiness endpoint.

Every response includes `X-Request-ID`. A valid incoming request ID is preserved;
otherwise the API generates one. Request logs are JSON objects with the request
ID, method, route template, status code, and duration. Query strings and request
bodies are not logged. Keep Uvicorn's default access logger disabled because it
includes raw query strings.

Configure alerts before launch:

| Signal | Initial alert |
| --- | --- |
| Readiness | Two consecutive failures over two minutes |
| API 5xx | More than 1% of requests for five minutes |
| API latency | p95 above one second for ten minutes |
| Database | Connection saturation above 80% for ten minutes |
| Backups | No successful logical backup in 26 hours |
| Storage | Database or backup storage above 80% |
| Authentication | Sustained 401/403 increase above the normal baseline |
| Payments/webhooks | Failed event or retry backlog above zero for five minutes |

Alerts must route to an actively monitored owner and include the deployment,
request ID, UTC time range, and relevant log query.

## Logical backup

Logical backups supplement managed point-in-time recovery; they do not replace it.
Run the backup job at least daily from a restricted worker with a `pg_dump`
version equal to or newer than the PostgreSQL server:

```bash
cd backend
poetry run python -m scripts.database_snapshot backup \
  --output-dir /secure/auvora-recovery \
  --keep 30
```

The command:

- Requires `BACKUP_DATABASE_URL` because forced tenant RLS prevents complete
  logical backups by normal application and schema-owner roles.
- Uses the dedicated read-only `BYPASSRLS` role without placing its password in
  process arguments.
- Writes a PostgreSQL custom-format snapshot atomically.
- Creates a JSON manifest containing the source database, size, and SHA-256.
- Restricts the local snapshot and manifest to the worker account.
- Verifies the completed snapshot before pruning old snapshot/manifest pairs.

### Scheduled nightly backup (production)

Production runs the backup as a scheduled Fly Machine in its own app,
`auvora-wellness-crm-backup`, so `BACKUP_DATABASE_URL` is never present in the API
app. Snapshots are written to the encrypted Fly volume `wellness_backups`, mounted at
`/backups`. That volume is outside Neon, and Fly takes daily volume snapshots of it
with 5-day retention. The last 30 snapshots are kept.

Build and push a new worker image after changing `scripts/` or `Dockerfile.backup`:

```bash
cd backend
flyctl deploy --config fly.backup.toml --build-only --push --remote-only \
  --image-label nightly-vN -a auvora-wellness-crm-backup
flyctl machine update <machine-id> -a auvora-wellness-crm-backup \
  --image registry.fly.io/auvora-wellness-crm-backup:nightly-vN --yes
```

First-time setup (already done for production):

```bash
flyctl apps create auvora-wellness-crm-backup
flyctl volumes create wellness_backups -a auvora-wellness-crm-backup -r iad -s 1
flyctl secrets set --stage -a auvora-wellness-crm-backup BACKUP_DATABASE_URL=...
flyctl machine run registry.fly.io/auvora-wellness-crm-backup:nightly-v1 \
  -a auvora-wellness-crm-backup -r iad --schedule daily --restart no \
  --volume wellness_backups:/backups --vm-memory 512
```

Check recent runs with `flyctl logs -a auvora-wellness-crm-backup` (each run prints
the snapshot path). To restore, start a one-off machine with the volume attached and
run `python -m scripts.database_snapshot restore` with `MIGRATION_DATABASE_URL`
set. Use `--confirm-database` as described below.

Copy both files to encrypted storage in a second failure domain. Restrict read
access to the recovery operators. Do not place backups in the repository,
application container filesystem, or a publicly accessible bucket.

Provision the production backup principal with a generated password:

```sql
CREATE ROLE auvora_backup LOGIN PASSWORD '<generated-secret>'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT BYPASSRLS;
GRANT CONNECT ON DATABASE auvora_wellness TO auvora_backup;
GRANT USAGE ON SCHEMA public TO auvora_backup;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO auvora_backup;
GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO auvora_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE auvora_schema_owner IN SCHEMA public
  GRANT SELECT ON TABLES TO auvora_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE auvora_schema_owner IN SCHEMA public
  GRANT SELECT ON SEQUENCES TO auvora_backup;
```

The role can read across tenant RLS solely so `pg_dump` can produce a complete
snapshot. It must not receive write privileges or application access.

Verify any stored snapshot without database access:

```bash
poetry run python -m scripts.database_snapshot verify \
  /secure/auvora-recovery/auvora-recovery-YYYYMMDDTHHMMSSffffffZ.dump
```

## Restore drill

Run a restore drill at least monthly in an isolated, disposable PostgreSQL
database. Never test restoration against production.

1. Create the disposable database and the same schema-owner/runtime roles.
2. Point `MIGRATION_DATABASE_URL` and `DATABASE_URL` at the disposable database.
3. Verify the selected snapshot.
4. Restore with an exact target-database confirmation:

```bash
cd backend
poetry run python -m scripts.database_snapshot restore \
  /secure/auvora-recovery/auvora-recovery-YYYYMMDDTHHMMSSffffffZ.dump \
  --confirm-database auvora_wellness_restore_drill \
  --allow-different-database
```

The restore checks the manifest and checksum before invoking `pg_restore`, then
applies outstanding Alembic migrations and restores restricted runtime grants.
Afterward:

1. Run the PostgreSQL integration tests.
2. Verify tenant RLS is enabled and forced.
3. Verify append-only credit and financial protections.
4. Compare organization, client, appointment, invoice, payment, and ledger counts
   with the backup source.
5. Record elapsed time, result, snapshot timestamp, and operator.
6. Destroy the disposable database and securely delete local snapshot copies.

Launch targets are managed point-in-time recovery with an RPO of 15 minutes or
less and a tested RTO of two hours or less.

## Deployment

1. Confirm CI passes formatting, lint, type checking, tests, compilation,
   dependency audits, PostgreSQL migrations/RLS checks, health startup, and both
   production image builds.
2. Create and verify a pre-deployment backup.
3. Deploy the immutable backend and frontend images.
4. Run the migration job with the schema-owner role before shifting traffic.
5. Verify liveness and readiness.
6. Verify headerless protected access returns `401`.
7. Verify an owner can load Today, Calendar, Clients, Resources, Inbox, and
   Insights for a non-production validation tenant.
8. Verify another tenant's sentinel record is not visible.
9. Verify payment and communication providers are in the approved environment
   and mode before exercising them.
10. Watch readiness, 5xx, latency, database, authentication, and provider signals
    during the release window.

## Rollback

Application rollback uses the previous immutable images. Do not automatically
downgrade the database. Prefer a forward-compatible corrective migration.

If data restoration is required:

1. Stop writes and preserve the failed database for investigation.
2. Identify the approved recovery point.
3. Restore into a new database and run the restore verification checklist.
4. Rotate database credentials if exposure is possible.
5. Switch the application only after tenant, ledger, payment, and appointment
   invariants pass.
6. Record the incident timeline and notify affected customers as required.

## Incident response and secrets

- Treat cross-tenant exposure, unauthorized ledger mutation, payment duplication,
  backup loss, and authentication bypass as severity-one incidents.
- Disable affected traffic or provider integrations first; preserve evidence.
- Correlate events by `X-Request-ID` and UTC timestamps.
- Rotate a secret immediately after suspected exposure and at least every
  90 days where the provider does not manage rotation.
- Never paste credentials into tickets, logs, PRs, recordings, or chat.
- Complete a written post-incident review with corrective actions and owners.
