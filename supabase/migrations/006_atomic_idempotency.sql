-- Migration 006: Atomic Idempotency (unique constraint + updated_at for stale-reservation recovery)
alter table public.tool_executions add column if not exists updated_at timestamptz not null default now();

create unique index if not exists tool_executions_org_idem_uniq
  on public.tool_executions (org_id, idempotency_key)
  where idempotency_key <> '';
