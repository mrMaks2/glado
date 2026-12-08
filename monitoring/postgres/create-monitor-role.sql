-- Execute with psql as the DB administrator. Does not grant table writes.
-- Supply password interactively with \password; never put it in shell arguments.
SELECT 'CREATE ROLE glado_monitor LOGIN'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'glado_monitor')\gexec
GRANT pg_monitor TO glado_monitor;
ALTER ROLE glado_monitor SET statement_timeout = '5s';
ALTER ROLE glado_monitor SET default_transaction_read_only = on;
\password glado_monitor
-- Use the value in monitoring/secrets/postgres-exporter-password at the prompt.
-- If CONNECT was revoked from PUBLIC, separately GRANT CONNECT on the app DB.
