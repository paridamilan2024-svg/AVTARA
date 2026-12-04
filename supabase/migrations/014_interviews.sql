-- Migration 014: Interviews, Proctoring Observations, and Candidate Scorecards (Kriti)
CREATE TABLE IF NOT EXISTS public.interviews (
    id BIGSERIAL PRIMARY KEY,
    org_id TEXT NOT NULL,
    candidate_name TEXT NOT NULL DEFAULT '',
    candidate_email TEXT NOT NULL DEFAULT '',
    role_title TEXT NOT NULL DEFAULT '',
    job_description TEXT NOT NULL DEFAULT '',
    resume_text TEXT NOT NULL DEFAULT '',
    interviewer_name TEXT NOT NULL DEFAULT 'Kriti',
    meet_url TEXT NOT NULL DEFAULT '',
    scheduled_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'scheduled',
    overall_score DOUBLE PRECISION,
    integrity_score DOUBLE PRECISION,
    recommendation TEXT NOT NULL DEFAULT '',
    scorecard_json TEXT NOT NULL DEFAULT '{}',
    integrity_events_json TEXT NOT NULL DEFAULT '[]',
    transcript_json TEXT NOT NULL DEFAULT '[]',
    manager_email TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_interviews_org_created ON public.interviews (org_id, created_at DESC);

ALTER TABLE public.interviews ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS interviews_service_all ON public.interviews;
CREATE POLICY interviews_service_all ON public.interviews
    FOR ALL
    USING (auth.role() = 'service_role')
    WITH CHECK (auth.role() = 'service_role');
