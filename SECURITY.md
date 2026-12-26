# Security operations

Production and staging secrets are stored only in protected CI variables and
server-side environment files with mode `0600`. They must never be copied into
source archives, issue trackers, chat, frontend variables or logs.

## If a secret is exposed

1. Revoke or rotate it at the issuing service first (Django secret, database,
   SMTP, S3, T-Bank, Wildberries, Telegram, Sentry).
2. Replace the protected environment variable and redeploy.
3. Revoke active sessions when `SECRET_KEY` or JWT material changed.
4. Run the repository history scan (`gitleaks git --redact .`).
5. Record the incident and verify that old credentials no longer work.

Rotating WB credentials is an external operation and must be coordinated with
the cabinet owner. Never use a production token in `seed_dev`; local development
uses the inert `demo-wb-token-*` namespace, which all mutating integrations skip.

## Database encryption-key rotation

Set `FIELD_ENCRYPTION_KEYS` to a comma-separated key ring with the new Fernet
key first and the old key second. Verify and re-encrypt without printing values:

```shell
python manage.py rotate_token_encryption --dry-run
python manage.py rotate_token_encryption --apply --acknowledge-maintenance --expect-database <exact_database_name>
```

Stop web, worker, beat and other token writers for the entire apply transaction.
The command reads raw ciphertext, validates SHA-256 token hashes and rolls back
every update if any row fails, including soft-deleted records. A dry run performs
no writes. After a successful rotation run `--verify-primary`, remove the old key,
restart all processes and run `--verify-primary` again with only the new key.
Keep separately protected backup decryption material for the backup retention
period. See [the concrete incident and approval scope](docs/commercial/KEY_ROTATION.md).

## PostgreSQL backup and restore checks

The stage Compose stack runs `postgres-backup` once a day. It writes a
custom-format dump, validates its catalog, stores a SHA-256 checksum and removes
archives older than `BACKUP_RETENTION_DAYS` (14 by default). The
`postgres_backups` volume must also be covered by the infrastructure provider's
encrypted off-host snapshot policy.

When `BACKUP_OFFSITE_ENABLED=true`, `postgres-backup-offsite` also copies each
verified dump and checksum to the configured S3-compatible bucket. Enable
bucket-side encryption, versioning and lifecycle retention, and restrict these
credentials to the backup bucket.

`postgres-backup` becomes unhealthy if no successful backup is newer than
`BACKUP_MAX_AGE_SECONDS`. The `postgres-restore-check` service performs an
isolated restore automatically at startup and then every
`RESTORE_CHECK_INTERVAL_SECONDS`; it also exposes a Docker healthcheck. A manual
drill can still be run after high-risk migrations:

```shell
docker compose run --rm postgres-restore-check sh /opt/glado/verify_postgres_restore.sh
```

The check accepts only a temporary database name ending in `_restore_check`,
verifies the checksum, restores the latest archive with `--exit-on-error`, runs
a database query and removes the temporary database on exit.

## Source archives

Release artifacts are built by Docker from the allow-listed context governed by
`.dockerignore`. Ad-hoc archives must be produced from `git archive`, never from
the working directory. This excludes `.env`, databases, uploads, caches, dumps,
logs and untracked runtime files by construction:

```shell
git archive --format=tar.gz --output glado-source.tar.gz HEAD
```
