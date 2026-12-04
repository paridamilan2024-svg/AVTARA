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
