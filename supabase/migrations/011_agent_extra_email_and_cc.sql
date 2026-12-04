-- Add extra_email + optional IMAP sync credentials to AI Employees, and CC tracking to jobs

ALTER TABLE public.ai_employee_agents
  ADD COLUMN IF NOT EXISTS extra_email TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS imap_host TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS imap_password_enc TEXT NOT NULL DEFAULT '';

ALTER TABLE public.ai_employee_jobs
  ADD COLUMN IF NOT EXISTS cc_emails TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS delivery_role TEXT NOT NULL DEFAULT 'to',
  ADD COLUMN IF NOT EXISTS message_id TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS in_reply_to TEXT NOT NULL DEFAULT '';
