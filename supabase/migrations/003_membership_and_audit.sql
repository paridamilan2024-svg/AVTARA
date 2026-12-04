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
