-- Persist resumable Plan -> Approve -> Execute -> Verify workflows across instances
CREATE TABLE IF NOT EXISTS public.workflow_plans (
    id BIGSERIAL PRIMARY KEY,
    org_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    goal TEXT NOT NULL,
    steps_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    plan_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_approval',
    created_by TEXT NOT NULL DEFAULT '',
    approved_by TEXT NOT NULL DEFAULT '',
    approved_hash TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_workflow_plans_org_status
    ON public.workflow_plans (org_id, status, id DESC);

ALTER TABLE public.workflow_plans ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "org_member_read_workflow_plans" ON public.workflow_plans;
CREATE POLICY "org_member_read_workflow_plans" ON public.workflow_plans
    FOR SELECT USING (public.is_org_member(org_id));

DROP POLICY IF EXISTS "org_admin_write_workflow_plans" ON public.workflow_plans;
CREATE POLICY "org_admin_write_workflow_plans" ON public.workflow_plans
    FOR ALL USING (public.is_org_admin(org_id)) WITH CHECK (public.is_org_admin(org_id));
