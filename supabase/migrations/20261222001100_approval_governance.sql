-- Human oversight and approval governance (ADR-052, CLAUDE.md capability 15, MT-13 Phase 14).
--
-- * Approver authority: each approval names the role that must decide it. Proposals at or above
--   the tenant's escalation value (tenant_settings.limits.approval_escalation_value) need a
--   compliance officer; an approver can escalate any pending approval to compliance.
-- * Lifecycle: pending → approved | rejected | cancelled (requester or admin) | expired.
-- * approval_events: append-only history of every action (requested, escalated, approved,
--   rejected, cancelled, expired, refused) with actor and role — the oversight record.
-- * expire_due_approvals(): the one cross-tenant sweep (SECURITY DEFINER), marking overdue
--   approvals expired and returning them so their paused runs are closed and purged.

ALTER TABLE public.approvals DROP CONSTRAINT ck_approvals_status;
ALTER TABLE public.approvals
  ADD CONSTRAINT ck_approvals_status
    CHECK (status IN ('pending', 'approved', 'rejected', 'expired', 'cancelled')),
  ADD COLUMN required_role varchar(30) NOT NULL DEFAULT 'portfolio_manager',
  ADD COLUMN escalated_at timestamptz,
  ADD COLUMN escalated_by uuid,
  ADD CONSTRAINT ck_approvals_required_role
    CHECK (required_role IN ('portfolio_manager', 'compliance_officer'));

CREATE TABLE public.approval_events (
  id bigint GENERATED ALWAYS AS IDENTITY,
  tenant_id uuid NOT NULL,
  approval_id uuid NOT NULL,
  action varchar(12) NOT NULL,
  actor uuid,
  actor_role varchar(30),
  note varchar(500),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT pk_approval_events PRIMARY KEY (id),
  CONSTRAINT fk_approval_events_tenant_id_tenants
    FOREIGN KEY (tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
  CONSTRAINT fk_approval_events_approval_id_approvals
    FOREIGN KEY (approval_id) REFERENCES public.approvals (id) ON DELETE CASCADE,
  CONSTRAINT ck_approval_events_action CHECK (action IN
    ('requested', 'escalated', 'approved', 'rejected', 'cancelled', 'expired', 'refused'))
);
CREATE INDEX ix_approval_events_tenant_id ON public.approval_events (tenant_id);
CREATE INDEX ix_approval_events_approval_id ON public.approval_events (approval_id, id);

ALTER TABLE public.approval_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON public.approval_events FOR ALL
  USING (tenant_id = public.current_tenant_id())
  WITH CHECK (tenant_id = public.current_tenant_id());
CREATE TRIGGER tenant_id_immutable BEFORE UPDATE OF tenant_id ON public.approval_events
  FOR EACH ROW EXECUTE FUNCTION public.prevent_tenant_change();
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON public.approval_events FROM %I', r);
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'auronexa_app') THEN
    REVOKE ALL ON public.approval_events FROM auronexa_app;
    GRANT SELECT, INSERT ON public.approval_events TO auronexa_app;  -- oversight record
  END IF;
END $$;

-- Existing approvals: their creation is the first event.
INSERT INTO public.approval_events (tenant_id, approval_id, action, actor, created_at)
SELECT tenant_id, id, 'requested', requested_by, created_at FROM public.approvals;

CREATE FUNCTION public.expire_due_approvals()
RETURNS TABLE (approval_id uuid, tenant_id uuid, thread_id text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
  RETURN QUERY
  WITH due AS (
    UPDATE public.approvals a SET status = 'expired', updated_at = now()
     WHERE a.status = 'pending' AND a.expires_at < now()
    RETURNING a.id, a.tenant_id, a.thread_id::text
  ), logged AS (
    INSERT INTO public.approval_events (tenant_id, approval_id, action, note)
    SELECT due.tenant_id, due.id, 'expired', 'no decision before the deadline' FROM due
  )
  SELECT due.id, due.tenant_id, due.thread_id FROM due;
END $$;
REVOKE ALL ON FUNCTION public.expire_due_approvals() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.expire_due_approvals() TO auronexa_app;

-- Demo tenant escalation thresholds.
UPDATE public.tenant_settings
   SET limits = limits || '{"approval_escalation_value": 1000000}'::jsonb
 WHERE tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';
UPDATE public.tenant_settings
   SET limits = limits || '{"approval_escalation_value": 500000}'::jsonb
 WHERE tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a02';
