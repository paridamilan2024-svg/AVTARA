-- Add atomic distributed worker locking, unique idempotency, step execution tracking, and strict RLS/grants
ALTER TABLE IF EXISTS public.workflow_plans
    ADD COLUMN IF NOT EXISTS idempotency_key TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS locked_by TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS locked_at TEXT NOT NULL DEFAULT '';

DROP INDEX IF EXISTS public.idx_workflow_plans_org_idempotency;
CREATE UNIQUE INDEX IF NOT EXISTS idx_workflow_plans_org_idempotency_uniq
    ON public.workflow_plans (org_id, idempotency_key)
    WHERE idempotency_key <> '';

CREATE OR REPLACE FUNCTION public.claim_workflow_plan_lock(
    p_org_id TEXT,
    p_plan_id BIGINT,
    p_worker_id TEXT,
    p_now TEXT,
    p_stale_before TEXT
)
RETURNS TABLE(id BIGINT, locked_by TEXT)
LANGUAGE sql
SECURITY DEFINER
SET search_path = public
AS $$
    UPDATE public.workflow_plans
    SET locked_by = p_worker_id,
        locked_at = p_now
    WHERE workflow_plans.org_id = p_org_id::uuid
      AND workflow_plans.id = p_plan_id
      AND (workflow_plans.locked_by = '' OR workflow_plans.locked_at < p_stale_before)
    RETURNING workflow_plans.id, workflow_plans.locked_by;
$$;

REVOKE ALL ON FUNCTION public.claim_workflow_plan_lock(TEXT, BIGINT, TEXT, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.claim_workflow_plan_lock(TEXT, BIGINT, TEXT, TEXT, TEXT) TO service_role;

CREATE TABLE IF NOT EXISTS public.workflow_step_executions (
    idempotency_key TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    plan_id BIGINT NOT NULL,
    step_id TEXT NOT NULL,
    status TEXT NOT NULL,
    result_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_workflow_step_exec_org_plan
    ON public.workflow_step_executions (org_id, plan_id);

ALTER TABLE public.workflow_step_executions ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "org_member_read_workflow_step_executions" ON public.workflow_step_executions;
CREATE POLICY "org_member_read_workflow_step_executions" ON public.workflow_step_executions
    FOR SELECT USING (public.is_org_member(org_id::uuid));

DROP POLICY IF EXISTS "org_admin_write_workflow_step_executions" ON public.workflow_step_executions;
CREATE POLICY "org_admin_write_workflow_step_executions" ON public.workflow_step_executions
    FOR ALL USING (public.is_org_admin(org_id::uuid)) WITH CHECK (public.is_org_admin(org_id::uuid));

REVOKE ALL ON TABLE public.workflow_plans, public.workflow_step_executions FROM anon;
GRANT ALL ON TABLE public.workflow_plans, public.workflow_step_executions TO service_role;
