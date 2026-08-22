-- ---------------------------------------------------------------------------
-- NSQ.GUARD - Supabase row-level security
--
-- Run this in the Supabase SQL editor AFTER the application has created its
-- tables (they are created on first startup when DATABASE_URL is set).
--
-- Purpose: make it structurally impossible for one pharmacy to read another
-- pharmacy's stock, alerts or compliance ledger - enforced by the database, not
-- by application code. If a future API route forgets a WHERE clause, Postgres
-- still refuses to return the rows.
-- ---------------------------------------------------------------------------

-- 1. Link Supabase auth users to pharmacies -------------------------------

create table if not exists pharmacy_user (
    user_id     uuid    not null references auth.users(id) on delete cascade,
    pharmacy_id integer not null references pharmacy(id)   on delete cascade,
    role        text    not null default 'pharmacist'
                        check (role in ('pharmacist', 'owner', 'inspector')),
    created_at  timestamptz not null default now(),
    primary key (user_id, pharmacy_id)
);

-- Helper: which pharmacies may the current user see?
create or replace function current_pharmacies()
returns setof integer
language sql
stable
security definer
set search_path = public
as $$
    select pharmacy_id from pharmacy_user where user_id = auth.uid();
$$;


-- 2. Turn RLS on ------------------------------------------------------------

alter table pharmacy           enable row level security;
alter table inventory          enable row level security;
alter table alert              enable row level security;
alter table ledger             enable row level security;
alter table pharmacy_user      enable row level security;

-- The CDSCO feed is public data. Every authenticated user reads the same feed;
-- there is nothing tenant-specific in it, so it is deliberately not restricted.
alter table nsq_batch          enable row level security;


-- 3. Policies ---------------------------------------------------------------

drop policy if exists pharmacy_self_read on pharmacy;
create policy pharmacy_self_read on pharmacy
    for select using (id in (select current_pharmacies()));

drop policy if exists inventory_tenant on inventory;
create policy inventory_tenant on inventory
    for all
    using      (pharmacy_id in (select current_pharmacies()))
    with check (pharmacy_id in (select current_pharmacies()));

drop policy if exists alert_tenant on alert;
create policy alert_tenant on alert
    for all
    using      (pharmacy_id in (select current_pharmacies()))
    with check (pharmacy_id in (select current_pharmacies()));

drop policy if exists membership_self on pharmacy_user;
create policy membership_self on pharmacy_user
    for select using (user_id = auth.uid());

-- The feed is readable by anyone signed in, and writable by no one through the
-- API - it is populated by the sync process using the service role key, which
-- bypasses RLS by design.
drop policy if exists feed_read_all on nsq_batch;
create policy feed_read_all on nsq_batch
    for select using (auth.role() = 'authenticated');


-- 4. The ledger: readable and appendable, never mutable ---------------------
--
-- This is the part that matters legally. Separate policies rather than
-- "for all", so that no UPDATE or DELETE policy exists at all. A statement with
-- no permissive policy is denied - so the ledger cannot be rewritten even by
-- the pharmacy that owns it.

drop policy if exists ledger_read on ledger;
create policy ledger_read on ledger
    for select using (pharmacy_id in (select current_pharmacies()));

drop policy if exists ledger_append on ledger;
create policy ledger_append on ledger
    for insert with check (pharmacy_id in (select current_pharmacies()));

-- Belt and braces: block mutation at the trigger level too, so that even a
-- connection using the service role (which bypasses RLS) cannot quietly edit
-- history.
create or replace function ledger_is_append_only()
returns trigger
language plpgsql
as $$
begin
    raise exception
        'compliance ledger is append-only: entry % cannot be % - '
        'record a correcting entry instead',
        old.id, lower(tg_op);
end;
$$;

drop trigger if exists ledger_no_update on ledger;
create trigger ledger_no_update
    before update on ledger
    for each row execute function ledger_is_append_only();

drop trigger if exists ledger_no_delete on ledger;
create trigger ledger_no_delete
    before delete on ledger
    for each row execute function ledger_is_append_only();


-- 5. Indexes for the tenant filter -----------------------------------------

create index if not exists idx_inventory_tenant on inventory(pharmacy_id);
create index if not exists idx_alert_tenant     on alert(pharmacy_id, status);
create index if not exists idx_ledger_tenant    on ledger(pharmacy_id, created_at desc);
create index if not exists idx_nsq_batchkey     on nsq_batch(batch_key)
    where matchable = 1;


-- ---------------------------------------------------------------------------
-- Verifying it works
--
--   -- as pharmacy A's user:
--   select count(*) from inventory;          -- only A's rows
--   update ledger set notes = 'x';           -- ERROR: append-only
--   delete from ledger;                      -- ERROR: append-only
--
-- Linking a user to a pharmacy after they sign up:
--   insert into pharmacy_user (user_id, pharmacy_id, role)
--   values ('<uuid from auth.users>', 1, 'pharmacist');
-- ---------------------------------------------------------------------------
