-- =============================================================================
-- 001_init_avtara.sql
-- =============================================================================
-- AVTARA Multi-Tenant SaaS Schema (Run in both avtara-staging and avtara-prod Supabase projects)

create table if not exists public.organizations (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  plan text not null default 'free',
  owner_key text not null default '',
  created_at timestamptz not null default now()
);

create table if not exists public.free_trial_claims (
  owner_key text primary key,
  org_id uuid not null references public.organizations(id) on delete cascade,
  claimed_at timestamptz not null default now()
);

create table if not exists public.org_members (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null references public.organizations(id) on delete cascade,
  user_id uuid not null,
  role text not null default 'owner',
  created_at timestamptz not null default now(),
  unique (org_id, user_id)
);

-- Each company's Bring-Your-Own-AI config for tasks & Salesforce (Voice stays on platform Gemini Live)
create table if not exists public.org_ai_configs (
  org_id uuid primary key references public.organizations(id) on delete cascade,
  provider text not null default 'gemini', -- 'openai' | 'anthropic' | 'gemini'
  model text not null default 'gemini-3.5-flash-lite',
  api_key_enc text not null default '',
  base_url text not null default '',
  updated_at timestamptz not null default now()
);

create table if not exists public.meetings (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null references public.organizations(id) on delete cascade,
  meet_url text not null default '',
  bot_id text not null default '',
  status text not null default 'idle',
  summary text not null default '',
  created_at timestamptz not null default now()
);

create table if not exists public.meeting_messages (
  id bigserial primary key,
  org_id uuid not null references public.organizations(id) on delete cascade,
  meeting_id uuid references public.meetings(id) on delete cascade,
  speaker text not null,
  content text not null,
  created_at timestamptz not null default now()
);

create table if not exists public.tasks (
  id bigserial primary key,
  org_id uuid not null references public.organizations(id) on delete cascade,
  title text not null,
  status text not null default 'pending',
  result text not null default '',
  created_at timestamptz not null default now()
);

create table if not exists public.voice_usage (
  id bigserial primary key,
  org_id uuid not null references public.organizations(id) on delete cascade,
  seconds integer not null default 0,
  month_ym text not null,
  created_at timestamptz not null default now()
);

create table if not exists public.known_faces (
  id bigserial primary key,
  org_id uuid not null references public.organizations(id) on delete cascade,
  person_name text not null,
  role text not null default 'Teammate',
  photo_b64 text not null default '',
  voice_hint text not null default '',
  visual_notes text not null default '',
  created_at timestamptz not null default now()
);

create table if not exists public.calendar_configs (
  org_id uuid primary key references public.organizations(id) on delete cascade,
  ical_url text not null default '',
  auto_join boolean not null default true,
  lead_minutes integer not null default 1,
  updated_at timestamptz not null default now()
);

create table if not exists public.scheduled_meetings (
  id bigserial primary key,
  org_id uuid not null references public.organizations(id) on delete cascade,
  uid text not null,
  title text not null default '',
  meet_url text not null,
  platform text not null default 'google_meet',
  start_at text not null,
  end_at text not null default '',
  joined boolean not null default false,
  created_at timestamptz not null default now()
);

create table if not exists public.org_connectors (
  id bigserial primary key,
  org_id uuid not null references public.organizations(id) on delete cascade,
  name text not null,
  kind text not null default 'webhook',
  url text not null,
  enabled boolean not null default true,
  created_at timestamptz not null default now()
);

-- Enable Row-Level Security (RLS) on every tenant table
alter table public.organizations enable row level security;
alter table public.org_members enable row level security;
alter table public.org_ai_configs enable row level security;
alter table public.meetings enable row level security;
alter table public.meeting_messages enable row level security;
alter table public.tasks enable row level security;
alter table public.voice_usage enable row level security;
alter table public.known_faces enable row level security;

-- Helper: check membership in current JWT's auth.uid()
create or replace function public.is_org_member(target_org uuid)
returns boolean language sql stable security definer as $$
  select exists (
    select 1 from public.org_members m
    where m.org_id = target_org and m.user_id = auth.uid()
  );
$$;

create policy "org_member_read_orgs" on public.organizations
  for select using (public.is_org_member(id));

create policy "org_member_read_members" on public.org_members
  for select using (user_id = auth.uid() or public.is_org_member(org_id));

create policy "org_member_rw_ai" on public.org_ai_configs
  for all using (public.is_org_member(org_id)) with check (public.is_org_member(org_id));

create policy "org_member_rw_meetings" on public.meetings
  for all using (public.is_org_member(org_id)) with check (public.is_org_member(org_id));

create policy "org_member_rw_messages" on public.meeting_messages
  for all using (public.is_org_member(org_id)) with check (public.is_org_member(org_id));

create policy "org_member_rw_tasks" on public.tasks
  for all using (public.is_org_member(org_id)) with check (public.is_org_member(org_id));

create policy "org_member_rw_voice_usage" on public.voice_usage
  for all using (public.is_org_member(org_id)) with check (public.is_org_member(org_id));

create policy "org_member_rw_known_faces" on public.known_faces
  for all using (public.is_org_member(org_id)) with check (public.is_org_member(org_id));


-- =============================================================================
-- 002_strict_rls_and_rbac.sql
-- =============================================================================
-- Migration 002: Strict Tenant Isolation (RLS) & RBAC across all remaining tenant tables

alter table public.calendar_configs enable row level security;
alter table public.scheduled_meetings enable row level security;
alter table public.org_connectors enable row level security;
alter table public.free_trial_claims enable row level security;

create or replace function public.is_org_admin(target_org uuid)
returns boolean language sql stable security definer as $$
  select exists (
    select 1 from public.org_members m
    where m.org_id = target_org
      and m.user_id = auth.uid()
      and m.role in ('owner', 'admin')
  );
$$;

create policy "org_member_rw_calendar_configs" on public.calendar_configs
  for all using (public.is_org_member(org_id)) with check (public.is_org_admin(org_id));

create policy "org_member_rw_scheduled_meetings" on public.scheduled_meetings
  for all using (public.is_org_member(org_id)) with check (public.is_org_member(org_id));

create policy "org_admin_rw_connectors" on public.org_connectors
  for all using (public.is_org_member(org_id)) with check (public.is_org_admin(org_id));

create policy "org_admin_manage_members" on public.org_members
  for all using (public.is_org_admin(org_id)) with check (public.is_org_admin(org_id));

create policy "org_admin_update_org" on public.organizations
  for update using (public.is_org_admin(id)) with check (public.is_org_admin(id));


-- =============================================================================
-- 003_membership_and_audit.sql
-- =============================================================================
-- Migration 003: tables/columns the backend now uses for membership + audit, and a Postgres-ready audit log.
-- Run after 001 and 002. Safe to re-run (IF NOT EXISTS).

alter table public.org_members add column if not exists email text not null default '';
alter table public.scheduled_meetings add column if not exists gcal_event_id text not null default '';

create table if not exists public.tool_executions (
  id bigserial primary key,
  org_id uuid not null references public.organizations(id) on delete cascade,
  actor text not null default 'system',
  tool_name text not null,
  idempotency_key text not null default '',
  status text not null,
  request_json text not null default '{}',
  response_json text not null default '{}',
  error text not null default '',
  created_at timestamptz not null default now()
);

create index if not exists tool_executions_org_created_idx on public.tool_executions (org_id, id desc);
create index if not exists tool_executions_idem_idx on public.tool_executions (org_id, idempotency_key);

alter table public.tool_executions enable row level security;

-- Tenant admins can read their own audit trail; writes come only from the backend (service role).
drop policy if exists "org_admin_read_tool_executions" on public.tool_executions;
create policy "org_admin_read_tool_executions" on public.tool_executions
  for select using (public.is_org_admin(org_id));


-- =============================================================================
-- 004_complete_tenant_tables.sql
-- =============================================================================
-- Migration 004: Complete tenant-owned Postgres schema, foreign keys, RLS, and secret isolation.
-- Eliminates all SQLite-only and process-local production state when Supabase is enabled.

-- 1. Local auth users (backend service-role only; no client PostgREST access)
create table if not exists public.users (
  id uuid primary key default gen_random_uuid(),
  email text not null unique,
  password_hash text not null,
  created_at timestamptz not null default now()
);
alter table public.users enable row level security;

-- 2. Missing columns on existing tables
alter table public.org_members add column if not exists disabled boolean not null default false;
alter table public.known_faces add column if not exists voice_embedding text not null default '';

-- 3. Tighten org_ai_configs RLS so encrypted API keys are admin-only
drop policy if exists "org_member_rw_ai" on public.org_ai_configs;
drop policy if exists "org_admin_rw_ai" on public.org_ai_configs;
create policy "org_admin_rw_ai" on public.org_ai_configs
  for all using (public.is_org_admin(org_id)) with check (public.is_org_admin(org_id));

-- 4. Organization governance policies
create table if not exists public.org_policies (
  org_id uuid primary key references public.organizations(id) on delete cascade,
  require_approval boolean not null default true,
  blocked_tools text not null default '[]',
  retention_days integer not null default 90,
  updated_at timestamptz not null default now()
);
alter table public.org_policies enable row level security;
drop policy if exists "org_member_read_policies" on public.org_policies;
create policy "org_member_read_policies" on public.org_policies
  for select using (public.is_org_member(org_id));
drop policy if exists "org_admin_write_policies" on public.org_policies;
create policy "org_admin_write_policies" on public.org_policies
  for all using (public.is_org_admin(org_id)) with check (public.is_org_admin(org_id));

-- 5. Google Calendar OAuth tokens (encrypted, admin-only)
create table if not exists public.gcal_oauth_tokens (
  org_id uuid primary key references public.organizations(id) on delete cascade,
  refresh_enc text not null,
  updated_at timestamptz not null default now()
);
alter table public.gcal_oauth_tokens enable row level security;
drop policy if exists "org_admin_rw_gcal_tokens" on public.gcal_oauth_tokens;
create policy "org_admin_rw_gcal_tokens" on public.gcal_oauth_tokens
  for all using (public.is_org_admin(org_id)) with check (public.is_org_admin(org_id));

-- 6. Salesforce connections & OAuth credentials (encrypted, admin-only)
create table if not exists public.salesforce_connections (
  org_id uuid primary key references public.organizations(id) on delete cascade,
  instance_url text not null default '',
  token_enc text not null default '',
  refresh_enc text not null default '',
  client_id text not null default '',
  client_secret_enc text not null default '',
  login_url text not null default 'https://login.salesforce.com',
  updated_at timestamptz not null default now()
);
alter table public.salesforce_connections enable row level security;
drop policy if exists "org_admin_rw_salesforce" on public.salesforce_connections;
create policy "org_admin_rw_salesforce" on public.salesforce_connections
  for all using (public.is_org_admin(org_id)) with check (public.is_org_admin(org_id));

-- 7. Org guardrails
create table if not exists public.org_guardrails (
  org_id uuid primary key references public.organizations(id) on delete cascade,
  policy_json text not null default '{}',
  updated_at timestamptz not null default now()
);
alter table public.org_guardrails enable row level security;
drop policy if exists "org_member_read_guardrails" on public.org_guardrails;
create policy "org_member_read_guardrails" on public.org_guardrails
  for select using (public.is_org_member(org_id));
drop policy if exists "org_admin_write_guardrails" on public.org_guardrails;
create policy "org_admin_write_guardrails" on public.org_guardrails
  for all using (public.is_org_admin(org_id)) with check (public.is_org_admin(org_id));

-- 8. Org intelligence profiles & learned rules
create table if not exists public.org_intelligence_profiles (
  org_id uuid primary key references public.organizations(id) on delete cascade,
  summary text not null default '',
  details_json text not null default '{}',
  updated_at timestamptz not null default now()
);
alter table public.org_intelligence_profiles enable row level security;
drop policy if exists "org_member_read_intel_profiles" on public.org_intelligence_profiles;
create policy "org_member_read_intel_profiles" on public.org_intelligence_profiles
  for select using (public.is_org_member(org_id));
drop policy if exists "org_admin_write_intel_profiles" on public.org_intelligence_profiles;
create policy "org_admin_write_intel_profiles" on public.org_intelligence_profiles
  for all using (public.is_org_admin(org_id)) with check (public.is_org_admin(org_id));

create table if not exists public.org_learned_rules (
  id bigserial primary key,
  org_id uuid not null references public.organizations(id) on delete cascade,
  category text not null,
  rule_text text not null,
  created_at timestamptz not null default now()
);
create index if not exists org_learned_rules_org_idx on public.org_learned_rules (org_id, id desc);
alter table public.org_learned_rules enable row level security;
drop policy if exists "org_member_read_learned_rules" on public.org_learned_rules;
create policy "org_member_read_learned_rules" on public.org_learned_rules
  for select using (public.is_org_member(org_id));
drop policy if exists "org_admin_write_learned_rules" on public.org_learned_rules;
create policy "org_admin_write_learned_rules" on public.org_learned_rules
  for all using (public.is_org_admin(org_id)) with check (public.is_org_admin(org_id));

-- 9. Task platform sync sources
create table if not exists public.task_platform_sources (
  id bigserial primary key,
  org_id uuid not null references public.organizations(id) on delete cascade,
  platform text not null,
  name text not null,
  url text not null,
  last_synced_at text not null default '',
  created_at timestamptz not null default now()
);
create index if not exists task_platform_sources_org_idx on public.task_platform_sources (org_id, id desc);
alter table public.task_platform_sources enable row level security;
drop policy if exists "org_member_read_task_sources" on public.task_platform_sources;
create policy "org_member_read_task_sources" on public.task_platform_sources
  for select using (public.is_org_member(org_id));
drop policy if exists "org_admin_write_task_sources" on public.task_platform_sources;
create policy "org_admin_write_task_sources" on public.task_platform_sources
  for all using (public.is_org_admin(org_id)) with check (public.is_org_admin(org_id));

-- 10. Visual agent workflow & custom automation flows
create table if not exists public.org_workflows (
  org_id uuid primary key references public.organizations(id) on delete cascade,
  name text not null,
  nodes_json text not null default '[]',
  edges_json text not null default '[]',
  published boolean not null default true,
  updated_at timestamptz not null default now()
);
alter table public.org_workflows enable row level security;
drop policy if exists "org_member_read_workflows" on public.org_workflows;
create policy "org_member_read_workflows" on public.org_workflows
  for select using (public.is_org_member(org_id));
drop policy if exists "org_admin_write_workflows" on public.org_workflows;
create policy "org_admin_write_workflows" on public.org_workflows
  for all using (public.is_org_admin(org_id)) with check (public.is_org_admin(org_id));

create table if not exists public.org_custom_flows (
  id bigserial primary key,
  org_id uuid not null references public.organizations(id) on delete cascade,
  name text not null,
  description text not null default '',
  nodes_json text not null default '[]',
  edges_json text not null default '[]',
  published boolean not null default true,
  sf_flow_api_name text not null default '',
  updated_at timestamptz not null default now()
);
create index if not exists org_custom_flows_org_idx on public.org_custom_flows (org_id, id desc);
alter table public.org_custom_flows enable row level security;
drop policy if exists "org_member_read_custom_flows" on public.org_custom_flows;
create policy "org_member_read_custom_flows" on public.org_custom_flows
  for select using (public.is_org_member(org_id));
drop policy if exists "org_admin_write_custom_flows" on public.org_custom_flows;
create policy "org_admin_write_custom_flows" on public.org_custom_flows
  for all using (public.is_org_admin(org_id)) with check (public.is_org_admin(org_id));

-- 11. Shared OAuth nonce store (anti-replay across API instances; service-role only)
create table if not exists public.oauth_nonces (
  nonce text primary key,
  purpose text not null default 'oauth',
  expires_at timestamptz not null,
  created_at timestamptz not null default now()
);
alter table public.oauth_nonces enable row level security;

-- 12. Shared meeting dispatch state
create table if not exists public.meeting_dispatches (
  org_id uuid primary key references public.organizations(id) on delete cascade,
  summary text not null default '',
  agents_json text not null default '{}',
  updated_at timestamptz not null default now()
);
alter table public.meeting_dispatches enable row level security;
drop policy if exists "org_member_rw_meeting_dispatches" on public.meeting_dispatches;
create policy "org_member_rw_meeting_dispatches" on public.meeting_dispatches
  for all using (public.is_org_member(org_id)) with check (public.is_org_member(org_id));


-- =============================================================================
-- 005_approval_integrity.sql
-- =============================================================================
-- Migration 005: Approval & Execution Integrity columns on public.tasks
alter table public.tasks add column if not exists plan_json text not null default '';
alter table public.tasks add column if not exists plan_hash text not null default '';
alter table public.tasks add column if not exists approved_by text not null default '';
alter table public.tasks add column if not exists approved_at text not null default '';
alter table public.tasks add column if not exists expires_at text not null default '';
alter table public.tasks add column if not exists execution_status text not null default '';
alter table public.tasks add column if not exists approved_payload_json text not null default '';


-- =============================================================================
-- 006_atomic_idempotency.sql
-- =============================================================================
-- Migration 006: Atomic Idempotency (unique constraint + updated_at for stale-reservation recovery)
alter table public.tool_executions add column if not exists updated_at timestamptz not null default now();

create unique index if not exists tool_executions_org_idem_uniq
  on public.tool_executions (org_id, idempotency_key)
  where idempotency_key <> '';


-- =============================================================================
-- 007_durable_approval_audit.sql
-- =============================================================================
-- Migration 007: Full Durable Workflow & Approval Audit Columns
alter table public.tasks add column if not exists original_request text not null default '';
alter table public.tasks add column if not exists sf_ids_json text not null default '[]';
alter table public.tasks add column if not exists error_info text not null default '';
alter table public.tasks add column if not exists rollback_info text not null default '';
alter table public.tasks add column if not exists correlation_id text not null default '';
alter table public.tasks add column if not exists actor text not null default '';
alter table public.tasks add column if not exists updated_at text not null default '';
alter table public.tasks add column if not exists tool_responses_json text not null default '{}';

alter table public.tool_executions add column if not exists correlation_id text not null default '';


-- =============================================================================
-- 008_datasets_and_dashboards.sql
-- =============================================================================
-- Migration 008: Canonical Datasets, Schema Columns, Snapshot Rows & Dashboards (Multi-Tenant + RLS)

create table if not exists public.datasets (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references public.organizations(id) on delete cascade,
  name text not null,
  source_type text not null default 'excel',
  source_reference text not null default '',
  owner_id text not null default '',
  row_count integer not null default 0,
  status text not null default 'ready',
  refresh_status text not null default 'idle',
  latest_version_id integer not null default 1,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  deleted_at text not null default ''
);
create index if not exists datasets_org_idx on public.datasets (organization_id, created_at desc);
alter table public.datasets enable row level security;
drop policy if exists "org_member_rw_datasets" on public.datasets;
create policy "org_member_rw_datasets" on public.datasets
  for all using (public.is_org_member(organization_id)) with check (public.is_org_member(organization_id));

create table if not exists public.dataset_columns (
  id bigserial primary key,
  dataset_id uuid not null references public.datasets(id) on delete cascade,
  name text not null,
  technical_name text not null,
  data_type text not null default 'text',
  nullable boolean not null default true,
  role text not null default 'dimension',
  format text not null default '',
  is_hidden boolean not null default false
);
create index if not exists dataset_columns_ds_idx on public.dataset_columns (dataset_id, id asc);
alter table public.dataset_columns enable row level security;
drop policy if exists "org_member_rw_dataset_columns" on public.dataset_columns;
create policy "org_member_rw_dataset_columns" on public.dataset_columns
  for all using (
    exists (select 1 from public.datasets d where d.id = dataset_id and public.is_org_member(d.organization_id))
  );

create table if not exists public.dataset_rows (
  id bigserial primary key,
  dataset_id uuid not null references public.datasets(id) on delete cascade,
  version_id integer not null default 1,
  row_index integer not null,
  data_json text not null default '{}'
);
create index if not exists dataset_rows_ds_ver_idx on public.dataset_rows (dataset_id, version_id, row_index asc);
alter table public.dataset_rows enable row level security;
drop policy if exists "org_member_rw_dataset_rows" on public.dataset_rows;
create policy "org_member_rw_dataset_rows" on public.dataset_rows
  for all using (
    exists (select 1 from public.datasets d where d.id = dataset_id and public.is_org_member(d.organization_id))
  );

create table if not exists public.dashboards (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references public.organizations(id) on delete cascade,
  name text not null,
  description text not null default '',
  specification_json text not null default '{}',
  dataset_ids_json text not null default '[]',
  owner_id text not null default '',
  visibility text not null default 'org',
  created_from text not null default 'ui',
  conversation_id text not null default '',
  status text not null default 'active',
  version integer not null default 1,
  is_published boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  deleted_at text not null default ''
);
create index if not exists dashboards_org_idx on public.dashboards (organization_id, updated_at desc);
alter table public.dashboards enable row level security;
drop policy if exists "org_member_read_dashboards" on public.dashboards;
create policy "org_member_read_dashboards" on public.dashboards
  for select using (public.is_org_member(organization_id));
drop policy if exists "org_member_write_dashboards" on public.dashboards;
create policy "org_member_write_dashboards" on public.dashboards
  for all using (public.is_org_member(organization_id)) with check (public.is_org_member(organization_id));


-- =============================================================================
-- 009_enterprise_and_mcp_registry.sql
-- =============================================================================
-- Enterprise connectors, approval-gated write log, and dynamic MCP / OpenAPI tool registry

CREATE TABLE IF NOT EXISTS public.enterprise_connectors (
  org_id TEXT NOT NULL,
  system_key TEXT NOT NULL,
  enabled BOOLEAN NOT NULL DEFAULT TRUE,
  base_url TEXT NOT NULL DEFAULT '',
  auth_type TEXT NOT NULL DEFAULT 'bearer',
  product_variant TEXT NOT NULL DEFAULT '',
  credentials_enc TEXT NOT NULL DEFAULT '',
  scopes_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'not_configured',
  last_checked_at TEXT NOT NULL DEFAULT '',
  last_error TEXT NOT NULL DEFAULT '',
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (org_id, system_key)
);

CREATE TABLE IF NOT EXISTS public.enterprise_action_approvals (
  id BIGSERIAL PRIMARY KEY,
  org_id TEXT NOT NULL,
  system_key TEXT NOT NULL,
  operation TEXT NOT NULL,
  target_id TEXT NOT NULL,
  summary TEXT NOT NULL,
  payload_json TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'pending',
  requested_by TEXT NOT NULL DEFAULT '',
  approved_by TEXT NOT NULL DEFAULT '',
  result_json TEXT NOT NULL DEFAULT '{}',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  decided_at TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_enterprise_approvals_org
  ON public.enterprise_action_approvals (org_id, id DESC);

CREATE TABLE IF NOT EXISTS public.plugin_sources (
  id BIGSERIAL PRIMARY KEY,
  org_id TEXT NOT NULL,
  name TEXT NOT NULL,
  source_type TEXT NOT NULL,
  base_url TEXT NOT NULL,
  auth_type TEXT NOT NULL DEFAULT 'none',
  credentials_enc TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'connected',
  last_synced_at TEXT NOT NULL DEFAULT '',
  last_error TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_plugin_sources_org
  ON public.plugin_sources (org_id, id DESC);

CREATE TABLE IF NOT EXISTS public.registry_tools (
  id BIGSERIAL PRIMARY KEY,
  org_id TEXT NOT NULL,
  source_id BIGINT NOT NULL REFERENCES public.plugin_sources(id) ON DELETE CASCADE,
  source_type TEXT NOT NULL,
  source_name TEXT NOT NULL,
  tool_name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  input_schema_json TEXT NOT NULL DEFAULT '{}',
  http_method TEXT NOT NULL DEFAULT 'POST',
  http_path TEXT NOT NULL DEFAULT '',
  enabled BOOLEAN NOT NULL DEFAULT TRUE,
  approval_required BOOLEAN NOT NULL DEFAULT FALSE,
  allowed_roles_json TEXT NOT NULL DEFAULT '["owner","admin","member"]',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_registry_tools_org_name
  ON public.registry_tools (org_id, tool_name);

ALTER TABLE public.enterprise_connectors ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.enterprise_action_approvals ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.plugin_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.registry_tools ENABLE ROW LEVEL SECURITY;


-- =============================================================================
-- 010_ai_employee_agents.sql
-- =============================================================================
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


-- =============================================================================
-- 011_agent_extra_email_and_cc.sql
-- =============================================================================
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


-- =============================================================================
-- 012_workflow_plans.sql
-- =============================================================================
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


-- =============================================================================
-- 013_workflow_plan_locking.sql
-- =============================================================================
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


