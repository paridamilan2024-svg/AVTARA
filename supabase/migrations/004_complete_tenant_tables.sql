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
