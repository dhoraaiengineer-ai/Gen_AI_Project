-- Governed conversation memory (ADR-050, CLAUDE.md capability 11 and 20, MT-13 Phase 12).
--
-- * Classification: every message records the most sensitive data classification that produced
--   it; a conversation records the highest of its messages. Reads hide messages above the
--   reader's current clearance (clearance can be lowered after the fact).
-- * Retention: a conversation expires a set number of days after its last activity (tenant
--   setting retention.conversation_days, default 90) and is then purged with its messages.
--   `purge_expired_conversations` is the one cross-tenant path, narrowly scoped like the
--   ingestion claim (SECURITY DEFINER, deletes expired rows only, returns a count).

ALTER TABLE public.conversations
  ADD COLUMN classification varchar(12) NOT NULL DEFAULT 'internal',
  ADD COLUMN expires_at timestamptz NOT NULL DEFAULT (now() + interval '90 days'),
  ADD CONSTRAINT ck_conversations_classification
    CHECK (classification IN ('public', 'internal', 'restricted', 'confidential'));
CREATE INDEX ix_conversations_expires_at ON public.conversations (expires_at);

ALTER TABLE public.messages
  ADD COLUMN classification varchar(12) NOT NULL DEFAULT 'internal',
  ADD CONSTRAINT ck_messages_classification
    CHECK (classification IN ('public', 'internal', 'restricted', 'confidential'));

-- Existing history: sliding expiry from its last activity.
UPDATE public.conversations SET expires_at = updated_at + interval '90 days';

CREATE FUNCTION public.purge_expired_conversations()
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
  removed integer;
BEGIN
  DELETE FROM public.conversations WHERE expires_at < now();  -- messages cascade
  GET DIAGNOSTICS removed = ROW_COUNT;
  RETURN removed;
END $$;
REVOKE ALL ON FUNCTION public.purge_expired_conversations() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.purge_expired_conversations() TO auronexa_app;

-- Messages are history: the application adds and reads them, never rewrites them.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'auronexa_app') THEN
    REVOKE UPDATE ON public.messages FROM auronexa_app;
  END IF;
END $$;

-- Demo tenant retention.
UPDATE public.tenant_settings SET retention = retention || '{"conversation_days": 90}'::jsonb
 WHERE tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';
UPDATE public.tenant_settings SET retention = retention || '{"conversation_days": 30}'::jsonb
 WHERE tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a02';
