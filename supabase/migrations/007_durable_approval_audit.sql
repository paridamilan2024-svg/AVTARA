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
