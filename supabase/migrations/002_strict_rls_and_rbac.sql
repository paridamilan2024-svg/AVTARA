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
