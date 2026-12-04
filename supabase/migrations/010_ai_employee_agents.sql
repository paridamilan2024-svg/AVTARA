-- AI Employees (Agents) with email identities, inboxes, 6-stage execution logs, and email approval gates

CREATE TABLE IF NOT EXISTS public.ai_employee_agents (
  id BIGSERIAL PRIMARY KEY,
  org_id TEXT NOT NULL,
  name TEXT NOT NULL,
  role_title TEXT NOT NULL,
  email_address TEXT NOT NULL,
  department TEXT NOT NULL DEFAULT 'Engineering',
  skills_json TEXT NOT NULL DEFAULT '[]',
  require_deploy_approval BOOLEAN NOT NULL DEFAULT TRUE,
  status TEXT NOT NULL DEFAULT 'active',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ai_employee_agents_org
  ON public.ai_employee_agents (org_id, id ASC);

CREATE TABLE IF NOT EXISTS public.ai_employee_jobs (
  id BIGSERIAL PRIMARY KEY,
  org_id TEXT NOT NULL,
  task_code TEXT NOT NULL,
  agent_id BIGINT NOT NULL,
  agent_name TEXT NOT NULL,
  agent_role TEXT NOT NULL,
  agent_email TEXT NOT NULL,
  sender_name TEXT NOT NULL DEFAULT '',
  sender_email TEXT NOT NULL DEFAULT '',
  subject TEXT NOT NULL,
  body TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'awaiting_deploy_approval',
  stages_json TEXT NOT NULL DEFAULT '[]',
  report_json TEXT NOT NULL DEFAULT '{}',
  completion_email_subject TEXT NOT NULL DEFAULT '',
  completion_email_body TEXT NOT NULL DEFAULT '',
  linked_dashboard_id TEXT NOT NULL DEFAULT '',
  smtp_sent BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ai_employee_jobs_org
  ON public.ai_employee_jobs (org_id, id DESC);

ALTER TABLE public.ai_employee_agents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ai_employee_jobs ENABLE ROW LEVEL SECURITY;
