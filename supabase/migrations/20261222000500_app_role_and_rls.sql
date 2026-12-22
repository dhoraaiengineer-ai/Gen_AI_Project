-- Application database role and row-level security as real defence in depth (ADR-044, MT-4).
--
-- Until now the API connected as `postgres` (BYPASSRLS on Supabase), so RLS protected nothing on
-- the backend path. From here the API connects as `auronexa_app`: NOSUPERUSER, NOBYPASSRLS, not
-- the table owner, no DDL. Every transaction carries the trusted request scope in transaction-local
-- settings, set by the backend only after authentication and membership checks:
--   app.tenant_id                       the active tenant (all tenant tables)
--   app.user_id                         the app user (own memberships, visible tenants)
--   app.idp_issuer / app.idp_subject    the identity being resolved (app_users lookup)
-- Migrations, seeding and operator scripts keep using the admin role.
--
-- The role is created NOLOGIN here; `scripts.db_roles` grants LOGIN with the password from .env
-- (no secret in a migration). Phase 7 replaces the static password with Vault dynamic credentials.

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'auronexa_app') THEN
    CREATE ROLE auronexa_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
      NOBYPASSRLS NOINHERIT;
  END IF;
END $$;

-- ---------------------------------------------------------------- trusted scope helpers
CREATE OR REPLACE FUNCTION public.current_tenant_id() RETURNS uuid
LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid
$$;

CREATE OR REPLACE FUNCTION public.current_app_user_id() RETURNS uuid
LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT NULLIF(current_setting('app.user_id', true), '')::uuid
$$;

REVOKE ALL ON FUNCTION public.current_tenant_id(), public.current_app_user_id() FROM PUBLIC;

-- ---------------------------------------------------------------- privileges (least privilege)
GRANT USAGE ON SCHEMA public TO auronexa_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO auronexa_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO auronexa_app;
GRANT EXECUTE ON FUNCTION public.current_tenant_id(), public.current_app_user_id() TO auronexa_app;

-- Reference, identity, registry and governance tables are read-only for the application;
-- operators and migrations change them with the admin role.
REVOKE INSERT, UPDATE, DELETE ON
  public.instruments, public.market_data, public.benchmarks, public.financial_statements,
  public.roles, public.permissions, public.role_permissions, public.seed_state,
  public.tenants, public.app_users, public.tenant_memberships, public.tenant_settings,
  public.agents
FROM auronexa_app;
-- Audit is append-only for the application too (the trigger also blocks UPDATE/DELETE).
REVOKE UPDATE, DELETE, TRUNCATE ON public.audit_logs FROM auronexa_app;

ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO auronexa_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO auronexa_app;

-- ---------------------------------------------------------------- tenant isolation (rewritten)
-- One expression everywhere: the backend-set tenant. The Supabase JWT-claims branch is gone
-- (Supabase Auth is not used; Data API roles have no privileges).
DO $$
DECLARE
  t record;
BEGIN
  FOR t IN
    SELECT tablename FROM pg_policies
    WHERE schemaname = 'public' AND policyname = 'tenant_isolation' AND tablename <> 'agents'
  LOOP
    EXECUTE format('DROP POLICY tenant_isolation ON public.%I', t.tablename);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON public.%I FOR ALL '
      'USING (tenant_id = public.current_tenant_id()) '
      'WITH CHECK (tenant_id = public.current_tenant_id())', t.tablename);
  END LOOP;
END $$;

DROP POLICY tenant_isolation ON public.agents;
CREATE POLICY tenant_isolation ON public.agents FOR ALL
  USING (tenant_id IS NULL OR tenant_id = public.current_tenant_id())
  WITH CHECK (tenant_id = public.current_tenant_id());

-- ---------------------------------------------------------------- non-tenant tables
-- Shared reference data: readable by the application, never writable by it.
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['instruments', 'market_data', 'benchmarks', 'financial_statements',
                           'roles', 'permissions', 'role_permissions', 'seed_state'] LOOP
    EXECUTE format('CREATE POLICY app_read ON public.%I FOR SELECT TO auronexa_app USING (true)', t);
  END LOOP;
END $$;

-- Tenants: only the active tenant and tenants the resolved user belongs to are visible, so a bug
-- cannot list other customers.
CREATE POLICY tenant_visibility ON public.tenants FOR SELECT TO auronexa_app
  USING (
    id = public.current_tenant_id()
    OR id IN (SELECT m.tenant_id FROM public.tenant_memberships m
              WHERE m.user_id = public.current_app_user_id())
  );

-- Identities: only the identity being resolved, or the resolved user.
CREATE POLICY identity_lookup ON public.app_users FOR SELECT TO auronexa_app
  USING (
    id = public.current_app_user_id()
    OR (idp_issuer = current_setting('app.idp_issuer', true)
        AND idp_subject = current_setting('app.idp_subject', true))
  );

-- Memberships: the active tenant's (tenant_isolation) or the resolved user's own.
CREATE POLICY own_memberships ON public.tenant_memberships FOR SELECT TO auronexa_app
  USING (user_id = public.current_app_user_id());

-- LangGraph checkpoints carry no tenant column: the runner checks the paused run's tenant before
-- resuming (tenant-namespaced checkpoints arrive with Phase 10).
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['checkpoint_migrations', 'checkpoints', 'checkpoint_blobs',
                           'checkpoint_writes'] LOOP
    EXECUTE format('CREATE POLICY app_checkpoints ON public.%I FOR ALL TO auronexa_app '
                   'USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- Legacy profiles (superseded by app_users + tenant_memberships) stay tenant-isolated.
