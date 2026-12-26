-- Audit integrity, AI risk register and incident response (ADR-053, CLAUDE.md capabilities 14,
-- 16 and 19, MT-13 Phase 15).
--
-- * Tamper-evident audit: each audit row carries row_hash = sha256(prev_hash | canonical row),
--   chained per tenant (advisory lock: one writer at a time per tenant). The table was already
--   append-only; now editing or deleting a row — even as a database administrator with the
--   trigger disabled — breaks the chain, and verify_audit_chain() names the first bad row.
-- * ai_risks: the AI risk register (platform risks: tenant_id NULL; tenant risks: own tenant).
-- * incidents + incident_actions: severity, lifecycle, containment actions (append-only) and
--   the post-incident review.

-- ---------------------------------------------------------------- audit hash chain
ALTER TABLE public.audit_logs
  ADD COLUMN prev_hash char(64),
  ADD COLUMN row_hash char(64);
CREATE INDEX ix_audit_logs_tenant_id_id ON public.audit_logs (tenant_id, id);

CREATE FUNCTION public.audit_row_digest(prev text, a public.audit_logs) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path = '' AS $$
  SELECT encode(sha256(convert_to(concat_ws(E'\x1f',
    prev, a.tenant_id::text, coalesce(a.request_id, ''), coalesce(a.trace_id, ''),
    coalesce(a.user_id::text, ''), coalesce(a.user_role, ''), a.action, coalesce(a.resource, ''),
    a.decision, coalesce(a.reason, ''), a.details::text,
    to_char(a.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US')), 'UTF8')), 'hex')
$$;

CREATE FUNCTION public.audit_logs_chain() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
  prev text;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('audit:' || NEW.tenant_id::text, 0));
  SELECT l.row_hash INTO prev FROM public.audit_logs l
   WHERE l.tenant_id = NEW.tenant_id ORDER BY l.id DESC LIMIT 1;
  NEW.prev_hash := coalesce(prev, repeat('0', 64));
  NEW.row_hash := public.audit_row_digest(NEW.prev_hash, NEW);
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.audit_logs_chain() FROM PUBLIC;

-- Chain the existing history (oldest first), then enforce it on every new row.
ALTER TABLE public.audit_logs DISABLE TRIGGER audit_logs_no_update_delete;
DO $$
DECLARE
  t uuid;
  r public.audit_logs;
  prev text;
BEGIN
  FOR t IN SELECT DISTINCT tenant_id FROM public.audit_logs LOOP
    prev := repeat('0', 64);
    FOR r IN SELECT * FROM public.audit_logs WHERE tenant_id = t ORDER BY id LOOP
      r.prev_hash := prev;
      UPDATE public.audit_logs SET prev_hash = prev, row_hash = public.audit_row_digest(prev, r)
       WHERE id = r.id RETURNING row_hash INTO prev;
    END LOOP;
  END LOOP;
END $$;
ALTER TABLE public.audit_logs ENABLE TRIGGER audit_logs_no_update_delete;
ALTER TABLE public.audit_logs ALTER COLUMN prev_hash SET NOT NULL,
                              ALTER COLUMN row_hash SET NOT NULL;
CREATE TRIGGER audit_logs_chain BEFORE INSERT ON public.audit_logs
  FOR EACH ROW EXECUTE FUNCTION public.audit_logs_chain();

-- Verify the current tenant's chain: rows checked and the first row that does not match.
CREATE FUNCTION public.verify_audit_chain()
RETURNS TABLE (checked bigint, first_bad_id bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
DECLARE
  tenant uuid := public.current_tenant_id();
  r public.audit_logs;
  prev text := repeat('0', 64);
  n bigint := 0;
BEGIN
  IF tenant IS NULL THEN
    RAISE EXCEPTION 'no tenant in scope';
  END IF;
  FOR r IN SELECT * FROM public.audit_logs WHERE tenant_id = tenant ORDER BY id LOOP
    n := n + 1;
    IF r.prev_hash <> prev OR r.row_hash <> public.audit_row_digest(prev, r) THEN
      RETURN QUERY SELECT n, r.id;
      RETURN;
    END IF;
    prev := r.row_hash;
  END LOOP;
  RETURN QUERY SELECT n, NULL::bigint;
END $$;
REVOKE ALL ON FUNCTION public.verify_audit_chain() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.verify_audit_chain() TO auronexa_app;

-- ---------------------------------------------------------------- AI risk register
CREATE TABLE public.ai_risks (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid,
  key varchar(40) NOT NULL,
  title varchar(160) NOT NULL,
  description varchar(2000) NOT NULL,
  affected_system varchar(120) NOT NULL,
  owner varchar(160) NOT NULL,
  likelihood smallint NOT NULL,
  impact smallint NOT NULL,
  score smallint GENERATED ALWAYS AS (likelihood * impact) STORED,
  treatment varchar(10) NOT NULL,
  status varchar(12) NOT NULL DEFAULT 'open',
  controls varchar(2000),
  review_date date NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_ai_risks PRIMARY KEY (id),
  CONSTRAINT fk_ai_risks_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
  CONSTRAINT ck_ai_risks_likelihood CHECK (likelihood BETWEEN 1 AND 5),
  CONSTRAINT ck_ai_risks_impact CHECK (impact BETWEEN 1 AND 5),
  CONSTRAINT ck_ai_risks_treatment CHECK (treatment IN ('mitigate', 'accept', 'transfer', 'avoid')),
  CONSTRAINT ck_ai_risks_status CHECK (status IN ('open', 'mitigating', 'accepted', 'closed')),
  CONSTRAINT ck_ai_risks_key CHECK (key ~ '^[A-Z][A-Z0-9-]{2,39}$')
);
CREATE INDEX ix_ai_risks_tenant_id ON public.ai_risks (tenant_id);
CREATE UNIQUE INDEX uq_ai_risks_platform_key ON public.ai_risks (key) WHERE tenant_id IS NULL;
CREATE UNIQUE INDEX uq_ai_risks_tenant_key ON public.ai_risks (tenant_id, key)
  WHERE tenant_id IS NOT NULL;

-- ---------------------------------------------------------------- incidents
CREATE TABLE public.incidents (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid,
  severity varchar(4) NOT NULL,
  title varchar(160) NOT NULL,
  summary varchar(2000) NOT NULL,
  status varchar(10) NOT NULL DEFAULT 'open',
  opened_by varchar(160) NOT NULL,
  opened_at timestamptz NOT NULL DEFAULT now(),
  contained_at timestamptz,
  resolved_at timestamptz,
  closed_at timestamptz,
  review varchar(4000),
  risk_id uuid,
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_incidents PRIMARY KEY (id),
  CONSTRAINT fk_incidents_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
  CONSTRAINT fk_incidents_risk_id_ai_risks
    FOREIGN KEY (risk_id) REFERENCES public.ai_risks (id) ON DELETE SET NULL,
  CONSTRAINT ck_incidents_severity CHECK (severity IN ('sev1', 'sev2', 'sev3', 'sev4')),
  CONSTRAINT ck_incidents_status CHECK (status IN ('open', 'contained', 'resolved', 'closed')),
  -- A closed incident has its post-incident review.
  CONSTRAINT ck_incidents_review CHECK (status <> 'closed' OR review IS NOT NULL)
);
CREATE INDEX ix_incidents_tenant_id ON public.incidents (tenant_id);
CREATE INDEX ix_incidents_status ON public.incidents (status, opened_at);

CREATE TABLE public.incident_actions (
  id bigint GENERATED ALWAYS AS IDENTITY,
  incident_id uuid NOT NULL,
  tenant_id uuid,
  action varchar(40) NOT NULL,
  target varchar(200),
  actor varchar(160) NOT NULL,
  note varchar(1000),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_incident_actions PRIMARY KEY (id),
  CONSTRAINT fk_incident_actions_incident_id_incidents
    FOREIGN KEY (incident_id) REFERENCES public.incidents (id) ON DELETE CASCADE,
  CONSTRAINT fk_incident_actions_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE
);
CREATE INDEX ix_incident_actions_incident_id ON public.incident_actions (incident_id, id);
CREATE INDEX ix_incident_actions_tenant_id ON public.incident_actions (tenant_id);

-- ---------------------------------------------------------------- RLS and grants
-- Platform rows (tenant_id NULL) are visible to every tenant, writable by operators only.
DO $$
DECLARE
  t text;
  r text;
BEGIN
  FOREACH t IN ARRAY ARRAY['ai_risks', 'incidents', 'incident_actions'] LOOP
    EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY tenant_isolation ON public.%I FOR SELECT '
                   'USING (tenant_id IS NULL OR tenant_id = public.current_tenant_id())', t);
    EXECUTE format('CREATE POLICY tenant_write ON public.%I FOR INSERT '
                   'WITH CHECK (tenant_id = public.current_tenant_id())', t);
    EXECUTE format('CREATE POLICY tenant_update ON public.%I FOR UPDATE '
                   'USING (tenant_id = public.current_tenant_id()) '
                   'WITH CHECK (tenant_id = public.current_tenant_id())', t);
    EXECUTE format('CREATE TRIGGER tenant_id_immutable BEFORE UPDATE OF tenant_id ON public.%I '
                   'FOR EACH ROW EXECUTE FUNCTION public.prevent_tenant_change()', t);
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
        EXECUTE format('REVOKE ALL ON public.%I FROM %I', t, r);
      END IF;
    END LOOP;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'auronexa_app') THEN
    REVOKE ALL ON public.ai_risks, public.incidents, public.incident_actions FROM auronexa_app;
    GRANT SELECT, INSERT, UPDATE ON public.ai_risks, public.incidents TO auronexa_app;
    GRANT SELECT, INSERT ON public.incident_actions TO auronexa_app;  -- the response record
  END IF;
END $$;

-- ---------------------------------------------------------------- platform risk register
-- Risks identified while building Phases 8–14 (see the ADRs named in controls).
INSERT INTO public.ai_risks (key, title, description, affected_system, owner, likelihood, impact,
                             treatment, status, controls, review_date) VALUES
('AIR-MALWARE', 'No production malware scanner',
 'Uploads are checked for type, size and the EICAR signature only; real malware detection needs ClamAV or Defender.',
 'document ingestion', 'platform-team', 3, 4, 'mitigate', 'open',
 'ADR-046: unscanned files refused outside local; private storage; parsing in worker.', '2027-01-31'),
('AIR-BASELINE-MODELS', 'Baseline models approved without evaluation evidence',
 'The seven models in use before the registry were approved as a baseline, not on a passed evaluation run.',
 'model registry', 'platform-team', 2, 3, 'mitigate', 'open',
 'ADR-047: re-approve each with scripts.evaluate --answers --judge evidence.', '2027-01-31'),
('AIR-METEORJSON', 'Unreviewed transitive dependency (meteorjson)',
 'New LangGraph releases depend on meteorjson, a package matching a typosquat pattern; blocked pending review.',
 'supply chain', 'platform-team', 2, 5, 'avoid', 'mitigating',
 'ADR-047: capped langgraph-checkpoint-postgres; lock denylist test.', '2027-01-15'),
('AIR-CVE-NOFIX', 'Dependencies with advisories and no fixed release',
 'langgraph-sdk, lightgbm, orjson and pillow have open advisories without a usable fix.',
 'supply chain', 'platform-team', 2, 3, 'accept', 'accepted',
 'ADR-047: scripts.supply_chain on every release; upgrade when fixes ship.', '2027-01-15'),
('AIR-INJECTION', 'Paraphrased or translated prompt injection',
 'Pattern-based detection (normalised) can miss reworded or translated injections in questions or documents.',
 'agents and RAG', 'platform-team', 3, 3, 'mitigate', 'mitigating',
 'ADR-052: normalised guardrails; untrusted-text sanitising; tool allowlists; drafts behind approval.', '2027-02-28'),
('AIR-INLINE-CHECKPOINT', 'Unencrypted primitive values in paused checkpoints',
 'LangGraph stores ids, role and the redacted question inline in plaintext JSONB for paused runs.',
 'agent runtime', 'platform-team', 1, 3, 'accept', 'accepted',
 'ADR-048: RLS, least-privilege role, retention (only paused runs keep state).', '2027-03-31'),
('AIR-SHARED-HMAC', 'Shared HMAC key between API and MCP servers',
 'A compromised MCP server could mint delegation tokens for other servers.',
 'MCP protocol', 'platform-team', 1, 4, 'mitigate', 'open',
 'ADR-051: audience-bound, single-use tokens; asymmetric workload identity planned for Azure.', '2027-03-31'),
('AIR-COST-ESTIMATES', 'LLM cost from list-price estimates',
 'Budgets use estimated cost; unknown models count as zero until priced.',
 'LLM gateway', 'platform-team', 3, 2, 'mitigate', 'open',
 'ADR-049: token budgets in addition to cost; reconcile with provider invoices.', '2027-02-28');
