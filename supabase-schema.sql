-- Espace privé de validation des festivals/concours/expositions.
-- À exécuter dans Supabase > SQL Editor, après avoir créé le projet.
create extension if not exists pgcrypto;

create table if not exists public.member_roles (
  user_id uuid primary key references auth.users(id) on delete cascade,
  email text not null,
  role text not null check (role in ('admin','editor','viewer')),
  created_at timestamptz not null default now()
);

create or replace function public.current_member_role()
returns text language sql stable security definer set search_path = public
as $$ select role from public.member_roles where user_id = auth.uid() limit 1 $$;

create or replace function public.is_member()
returns boolean language sql stable security definer set search_path = public
as $$ select exists(select 1 from public.member_roles where user_id = auth.uid()) $$;

create table if not exists public.events (
  event_id text primary key,
  name text not null,
  kind text not null check (kind in ('festival','contest','expo')),
  deadline date null,
  date_status text not null default 'unknown' check (date_status in ('validated','to_check','estimated','unknown')),
  source_url text,
  note text,
  original_meta text,
  updated_at timestamptz not null default now(),
  updated_by uuid references auth.users(id)
);

create table if not exists public.event_deletions (
  event_id text primary key,
  event_name text not null,
  kind text not null check (kind in ('festival','contest')),
  deleted_by uuid references auth.users(id),
  deleted_at timestamptz not null default now()
);

create table if not exists public.event_history (
  id bigint generated always as identity primary key,
  event_id text not null,
  event_name text not null,
  old_deadline date,
  new_deadline date,
  old_status text,
  new_status text,
  changed_by uuid references auth.users(id),
  changed_at timestamptz not null default now(),
  action text not null default 'update' check (action in ('update','delete'))
);

-- Migration idempotente pour les projets ayant déjà créé event_history.
alter table public.event_history add column if not exists action text not null default 'update';

create or replace function public.log_event_change()
returns trigger language plpgsql security definer set search_path = public
as $$
begin
  if old.deadline is distinct from new.deadline or old.date_status is distinct from new.date_status then
    insert into public.event_history(event_id,event_name,old_deadline,new_deadline,old_status,new_status,changed_by)
    values(new.event_id,new.name,old.deadline,new.deadline,old.date_status,new.date_status,auth.uid());
  end if;
  new.updated_at := now();
  new.updated_by := auth.uid();
  return new;
end; $$;
drop trigger if exists events_log_change on public.events;
create trigger events_log_change before update on public.events
for each row execute function public.log_event_change();

-- Journalise les suppressions administrateur avant la disparition de la fiche.
create or replace function public.log_event_deletion()
returns trigger language plpgsql security definer set search_path = public
as $$
begin
  insert into public.event_history(event_id,event_name,old_deadline,new_deadline,old_status,new_status,changed_by,action)
  values(old.event_id,old.name,old.deadline,null,old.date_status,null,auth.uid(),'delete');
  if old.kind in ('festival','contest') then
    insert into public.event_deletions(event_id,event_name,kind,deleted_by)
    values(old.event_id,old.name,old.kind,auth.uid()) on conflict(event_id) do nothing;
  end if;
  return old;
end; $$;
drop trigger if exists events_log_delete on public.events;
create trigger events_log_delete before delete on public.events
for each row execute function public.log_event_deletion();

-- Import initial depuis data.json : ne supprime jamais et ne remplace jamais
-- une date déjà présente. Les événements sans date sont conservés.
create or replace function public.import_initial_events(payload jsonb)
returns integer language plpgsql security definer set search_path = public
as $$
declare item jsonb; inserted_count integer := 0; d date; s text;
begin
  if public.current_member_role() <> 'admin' then raise exception 'Accès administrateur requis'; end if;
  for item in select value from jsonb_array_elements(payload) loop
    -- Une suppression administrateur reste effective même lors d'un nouvel import.
    if exists(select 1 from public.event_deletions where event_id=item->>'id') then
      continue;
    end if;
    d := nullif(item->>'dl','')::date;
    s := case when coalesce(item->>'verified','') <> '' then 'validated'
              when d is null then 'unknown' else 'estimated' end;
    insert into public.events(event_id,name,kind,deadline,date_status,source_url,note,original_meta)
    values(item->>'id',item->>'name',item->>'kind',d,s,coalesce(item->>'source',item->>'url'),coalesce(item->>'note',item->>'rem'),item->>'meta')
    on conflict(event_id) do update set
      name=excluded.name, kind=excluded.kind, source_url=excluded.source_url,
      note=excluded.note, original_meta=excluded.original_meta;
    inserted_count := inserted_count + 1;
  end loop;
  return inserted_count;
end; $$;

alter table public.member_roles enable row level security;
alter table public.events enable row level security;
alter table public.event_history enable row level security;
alter table public.event_deletions enable row level security;

-- Un membre voit son propre rôle; seuls les admins gèrent les rôles.
drop policy if exists roles_read_self_or_admin on public.member_roles;
create policy roles_read_self_or_admin on public.member_roles for select to authenticated
using (user_id = auth.uid() or public.current_member_role() = 'admin');
drop policy if exists roles_admin_manage on public.member_roles;
create policy roles_admin_manage on public.member_roles for all to authenticated
using (public.current_member_role() = 'admin') with check (public.current_member_role() = 'admin');

-- Tous les membres voient la liste; admins et éditeurs modifient les dates.
drop policy if exists events_member_read on public.events;
create policy events_member_read on public.events for select to authenticated using (public.is_member());
drop policy if exists events_editor_update on public.events;
create policy events_editor_update on public.events for update to authenticated
using (public.current_member_role() in ('admin','editor'))
with check (public.current_member_role() in ('admin','editor'));
drop policy if exists events_admin_insert on public.events;
create policy events_admin_insert on public.events for insert to authenticated
with check (public.current_member_role() = 'admin');
-- Seuls les administrateurs peuvent supprimer un événement.
drop policy if exists events_admin_delete on public.events;
create policy events_admin_delete on public.events for delete to authenticated
using (public.current_member_role() = 'admin');

-- Les identifiants des événements supprimés sont lisibles publiquement pour
-- que la liste GitHub Pages les masque aussi ; aucune écriture directe n'est autorisée.
drop policy if exists event_deletions_public_read on public.event_deletions;
create policy event_deletions_public_read on public.event_deletions for select to anon, authenticated using (true);
revoke all on public.event_deletions from anon, authenticated;
grant select on public.event_deletions to anon, authenticated;

-- Historique visible par les membres, aucune modification directe autorisée.
drop policy if exists history_member_read on public.event_history;
create policy history_member_read on public.event_history for select to authenticated using (public.is_member());
revoke all on public.event_history from anon, authenticated;
grant select on public.event_history to authenticated;
revoke all on public.events from anon;
grant select, update, insert, delete on public.events to authenticated;
revoke all on public.member_roles from anon;
grant select, insert, update, delete on public.member_roles to authenticated;
grant execute on function public.import_initial_events(jsonb) to authenticated;
grant execute on function public.current_member_role() to authenticated;
grant execute on function public.is_member() to authenticated;
