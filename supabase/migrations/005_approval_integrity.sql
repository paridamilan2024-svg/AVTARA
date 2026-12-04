-- Migration 005: Approval & Execution Integrity columns on public.tasks
alter table public.tasks add column if not exists plan_json text not null default '';
alter table public.tasks add column if not exists plan_hash text not null default '';
alter table public.tasks add column if not exists approved_by text not null default '';
alter table public.tasks add column if not exists approved_at text not null default '';
alter table public.tasks add column if not exists expires_at text not null default '';
alter table public.tasks add column if not exists execution_status text not null default '';
alter table public.tasks add column if not exists approved_payload_json text not null default '';
