-- VIN Intelligence roles (run as the cluster superuser of the DEDICATED cluster only).
-- vin_owner: imports/migrations. vin_ro: runtime, read-only on tables; vPIC spVinDecode
-- needs TEMPORARY tables (temp tables of a session are private and dropped on commit).
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'vin_owner') THEN CREATE ROLE vin_owner LOGIN; END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'vin_ro') THEN CREATE ROLE vin_ro LOGIN; END IF;
END $$;
ALTER ROLE vin_ro SET statement_timeout = '3s';
ALTER ROLE vin_ro SET idle_in_transaction_session_timeout = '10s';
-- per database (run in vpic_<version> and vin_intelligence):
-- GRANT CONNECT, TEMPORARY ON DATABASE <db> TO vin_ro;
-- GRANT USAGE ON SCHEMA vpic|astra TO vin_ro;
-- GRANT SELECT ON ALL TABLES IN SCHEMA vpic|astra TO vin_ro;
-- GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA vpic TO vin_ro;
-- REVOKE CREATE ON SCHEMA public FROM PUBLIC;
