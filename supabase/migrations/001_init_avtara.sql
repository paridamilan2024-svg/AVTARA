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
