-- Supabase Data API roles get no access to application tables (ADR-041, CLAUDE.md §2.1).
--
-- FastAPI is the only data boundary. The baseline already revoked `anon` and `authenticated`;
-- `service_role` (BYPASSRLS on Supabase) is revoked too, so a leaked service key cannot read
-- application data through the Data API. Default privileges stop new tables created by this
-- migration role from being granted to these roles. Roles that do not exist (plain PostgreSQL,
-- Azure) are skipped.

DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I', r);
      EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', r);
      EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM %I', r);
      EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM %I', r);
    END IF;
  END LOOP;
END $$;
