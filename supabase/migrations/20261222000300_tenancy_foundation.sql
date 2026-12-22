-- Multi-tenant identity foundation (ADR-041, CLAUDE.md MT-2, MT-4).
--
-- * app_users: one row per identity-provider subject (issuer + subject), not per tenant.
-- * tenant_memberships: the server-side source of truth for "user U may act in tenant T with
--   role R". A token claim alone is never authoritative (MT-2); Phase 4 resolves every request
--   through this table.
-- * tenant_settings: per-tenant approved configuration (limits, retention, model policy). Tenant
--   settings can only narrow platform policy, never weaken it (MT-9).
-- * tenants.status gains 'offboarding' for the deletion workflow.
-- * tenant_id is immutable on every table that has it (trigger), so a row cannot be moved to
--   another tenant even by a buggy or compromised writer.
-- * Legacy `users` rows (Supabase Auth ids) are copied into app_users + tenant_memberships with
--   issuer 'supabase-legacy' until Keycloak replaces Supabase Auth (Phase 4).

-- ---------------------------------------------------------------- tenants lifecycle
ALTER TABLE public.tenants DROP CONSTRAINT ck_tenants_status;
ALTER TABLE public.tenants
  ADD CONSTRAINT ck_tenants_status CHECK (status IN ('active', 'suspended', 'offboarding'));

-- ---------------------------------------------------------------- identities
CREATE TABLE public.app_users (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  idp_issuer varchar(300) NOT NULL,
  idp_subject varchar(255) NOT NULL,
  email varchar(160),
  display_name varchar(120),
  status varchar(10) NOT NULL DEFAULT 'active',
  last_seen_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_app_users PRIMARY KEY (id),
  CONSTRAINT uq_app_users_idp_issuer_idp_subject UNIQUE (idp_issuer, idp_subject),
  CONSTRAINT ck_app_users_status CHECK (status IN ('active', 'disabled'))
);

-- ---------------------------------------------------------------- memberships
CREATE TABLE public.tenant_memberships (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  user_id uuid NOT NULL,
  role varchar(30) NOT NULL,
  status varchar(10) NOT NULL DEFAULT 'active',
  revoked_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_tenant_memberships PRIMARY KEY (id),
  CONSTRAINT fk_tenant_memberships_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
  CONSTRAINT fk_tenant_memberships_user_id_app_users
    FOREIGN KEY (user_id) REFERENCES public.app_users (id) ON DELETE CASCADE,
  CONSTRAINT fk_tenant_memberships_role_roles
    FOREIGN KEY (role) REFERENCES public.roles (name) ON DELETE RESTRICT,
  CONSTRAINT uq_tenant_memberships_tenant_id_user_id UNIQUE (tenant_id, user_id),
  CONSTRAINT ck_tenant_memberships_status CHECK (status IN ('active', 'suspended', 'revoked')),
  CONSTRAINT ck_tenant_memberships_revoked_at
    CHECK ((status = 'revoked') = (revoked_at IS NOT NULL))
);
CREATE INDEX ix_tenant_memberships_tenant_id ON public.tenant_memberships (tenant_id);
CREATE INDEX ix_tenant_memberships_user_id ON public.tenant_memberships (user_id);

-- ---------------------------------------------------------------- tenant settings
CREATE TABLE public.tenant_settings (
  tenant_id uuid NOT NULL,
  limits jsonb NOT NULL DEFAULT '{}'::jsonb,
  retention jsonb NOT NULL DEFAULT '{}'::jsonb,
  model_policy jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_tenant_settings PRIMARY KEY (tenant_id),
  CONSTRAINT fk_tenant_settings_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE
);
INSERT INTO public.tenant_settings (tenant_id) SELECT id FROM public.tenants
ON CONFLICT (tenant_id) DO NOTHING;

-- ---------------------------------------------------------------- legacy users → identities
INSERT INTO public.app_users (idp_issuer, idp_subject, email, display_name, status,
                              last_seen_at, created_at, updated_at)
SELECT 'supabase-legacy', u.id::text, u.email, u.display_name,
       CASE WHEN u.is_active THEN 'active' ELSE 'disabled' END,
       u.last_seen_at, u.created_at, u.updated_at
FROM public.users u
ON CONFLICT (idp_issuer, idp_subject) DO NOTHING;

INSERT INTO public.tenant_memberships (tenant_id, user_id, role, status)
SELECT u.tenant_id, a.id, u.role, CASE WHEN u.is_active THEN 'active' ELSE 'suspended' END
FROM public.users u
JOIN public.app_users a ON a.idp_issuer = 'supabase-legacy' AND a.idp_subject = u.id::text
ON CONFLICT (tenant_id, user_id) DO NOTHING;

-- ---------------------------------------------------------------- RLS (deny browser roles)
ALTER TABLE public.app_users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tenant_memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tenant_settings ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON public.app_users, public.tenant_memberships, '
                     'public.tenant_settings FROM %I', r);
    END IF;
  END LOOP;
END $$;

-- Same expression as the baseline's policies; Phase 6 replaces all of them together.
CREATE POLICY tenant_isolation ON public.tenant_memberships FOR ALL
  USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid,
         ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb
           -> 'app_metadata' ->> 'tenant_id'))::uuid))
  WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid,
              ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb
                -> 'app_metadata' ->> 'tenant_id'))::uuid));
CREATE POLICY tenant_isolation ON public.tenant_settings FOR ALL
  USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid,
         ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb
           -> 'app_metadata' ->> 'tenant_id'))::uuid))
  WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid,
              ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb
                -> 'app_metadata' ->> 'tenant_id'))::uuid));

-- ---------------------------------------------------------------- tenant_id is immutable
CREATE FUNCTION public.prevent_tenant_change() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id THEN
    RAISE EXCEPTION 'tenant_id is immutable (table %)', TG_TABLE_NAME
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.prevent_tenant_change() FROM PUBLIC;

-- Every current table with tenant_id. New tenant tables must add the trigger in their own
-- migration (enforced by tests/integration/test_database.py).
DO $$
DECLARE
  t record;
BEGIN
  FOR t IN
    SELECT c.table_name
    FROM information_schema.columns c
    JOIN information_schema.tables tb
      ON tb.table_schema = c.table_schema AND tb.table_name = c.table_name
    WHERE c.table_schema = 'public' AND c.column_name = 'tenant_id'
      AND tb.table_type = 'BASE TABLE'
  LOOP
    EXECUTE format('CREATE TRIGGER tenant_id_immutable BEFORE UPDATE OF tenant_id ON public.%I '
                   'FOR EACH ROW EXECUTE FUNCTION public.prevent_tenant_change()', t.table_name);
  END LOOP;
END $$;
