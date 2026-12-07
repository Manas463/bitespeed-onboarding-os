-- ---------------------------------------------------------------------------
-- The escalation ladder, finished.
--
-- Before this file, escalation_routes held a destination as free text
-- ('CS lead', '#onboarding-escalations') and v_attention showed it on a
-- screen nobody opened. A route that names a desk rather than a person is a
-- diagram; it cannot be assigned, acknowledged or timed.
--
-- Three things are added:
--   1. assign_rule   - how a route resolves to a real user_id
--   2. on_call       - who holds the pager between which dates
--   3. escalations   - the lifecycle row: opened, assigned, acknowledged,
--                      cleared. This is what makes time-to-acknowledge and
--                      time-to-clear computable at all. Nothing in the system
--                      timestamps a flag today; a flag is a boolean recomputed
--                      on every read, so the moment it first fired is lost
--                      unless something writes it down.
--
-- Escalations are DERIVED, never typed. fn_sync_escalations() opens a row for
-- every live flag that has none and closes every open row whose flag has gone.
-- It is idempotent and safe to call on every page load.
-- ---------------------------------------------------------------------------

-- ---------------------------------------------------------------- routes
alter table escalation_routes add column if not exists rung        int;
alter table escalation_routes add column if not exists assign_rule text;
alter table escalation_routes add column if not exists label       text;

comment on column escalation_routes.assign_rule is
  'How routes_to resolves to a person: internal_owner | sales_poc | on_call | founder';

-- All ten flags route somewhere. Four of them (f6..f9) had no route at all
-- before, which meant a third of the ladder had holes in it: the flag fired,
-- the account went red, and no destination existed.
--
-- Where the playbook names a desk this workspace does not staff - 'CS lead',
-- 'sales lead' - the route resolves to the person who is actually reachable
-- rather than to a role that does not exist. A review call that was never run
-- goes to that account's own sales POC, not to a generic lead. Writing the
-- real destination is the point; a route to nobody is what we are replacing.
insert into escalation_routes (trigger_key, routes_to, due_within, why, rung, assign_rule, label) values
  ('customer_concern',   'On-call, internal escalation channel', 'same day',
   'Friction becomes visible here and currently routes nowhere',
   1, 'on_call', 'Customer raised a concern'),

  ('f2_stale',           'Account owner', 'same day',
   'A milestone contradicting its prerequisite is an open item',
   2, 'internal_owner', 'Record contradicts its own prerequisite'),

  ('f10_open_questions', 'Onboarding manager', 'same day',
   'Accounts above the five-question line. Moves earlier than escalation does',
   3, 'internal_owner', 'Five or more open questions'),

  ('f4_no_value_d7',     'Onboarding manager, CS desk', 'same day',
   'Activation after day 10 converts at 0% in this data',
   4, 'internal_owner', 'No value event by day 7'),

  ('f3_review_overdue',  'Sales POC on the account', 'same day',
   '19 of 48 due calls were missed',
   5, 'sales_poc', 'Review date passed with no call'),

  ('f1_expired',         'Sales POC on the account, booked go/no-go', 'same day',
   'Accounts past their deadline, some after burning an extension',
   6, 'sales_poc', 'Trial expired, still marked live'),

  ('f5_escalation',      'On-call, internal escalation channel', 'same day',
   'An escalation is on the record and currently routes to whoever reads the group',
   7, 'on_call', 'Escalation raised by the customer'),

  ('f8_unowned_blocker', 'Account owner', 'same day',
   'A blocker with nobody against it is nobody''s work',
   8, 'internal_owner', 'Blocker with no named owner'),

  ('f9_date_error',      'Account owner', 'same day',
   'An event dated after the clock means the record disagrees with time',
   9, 'internal_owner', 'Event dated after the clock'),

  ('f7_value_unclaimed', 'Account owner', 'same day',
   'Value was earned and the customer was never told',
   10, 'internal_owner', 'Value earned and unclaimed'),

  ('f6_no_fwd_date',     'Account owner', 'same day',
   'No committed next contact. This is the mechanism behind the timeline requests',
   11, 'internal_owner', 'No forward update date'),

  ('founder_tagged',     'Weekly review, logged as a process failure', 'weekly',
   'Currently the normal route, in 3 of 4 groups',
   12, 'founder', 'Founder tagged in a customer group')
on conflict (trigger_key) do update set
  routes_to   = excluded.routes_to,
  due_within  = excluded.due_within,
  why         = excluded.why,
  rung        = excluded.rung,
  assign_rule = excluded.assign_rule,
  label       = excluded.label;


-- ---------------------------------------------------------------- on call
-- Who holds the pager. Dates are inclusive and are compared against
-- fn_clock(), not against now(), so the demo clock and the live clock behave
-- the same way.
create table if not exists on_call (
  on_call_id uuid primary key default uuid_generate_v4(),
  user_id    uuid not null references users,
  starts_on  date not null,
  ends_on    date not null,
  note       text,
  created_at timestamptz not null default now(),
  check (ends_on >= starts_on)
);

create index if not exists idx_on_call_window on on_call (starts_on, ends_on);

-- The most recently created cover wins where two overlap, so correcting a
-- rota is an insert rather than a delete. Returns null when nobody is on,
-- and callers fall back to the founder - an unassigned escalation is worse
-- than one assigned to the wrong desk.
create or replace function fn_on_call(p_on date default null)
  returns uuid language sql stable as
$$
  select user_id
    from on_call
   where coalesce(p_on, fn_clock()) between starts_on and ends_on
   order by created_at desc
   limit 1
$$;


-- ---------------------------------------------------------------- assignment
-- A route plus an account gives a person. Every branch falls back to the
-- founder rather than to null: the ladder exists so that nothing sits with
-- nobody.
create or replace function fn_escalation_assignee(p_account text, p_rule text)
  returns uuid language sql stable as
$$
  select coalesce(
    case p_rule
      when 'internal_owner' then (select internal_owner_id from accounts where account_id = p_account)
      when 'sales_poc'      then (select sales_poc_id      from accounts where account_id = p_account)
      when 'on_call'        then fn_on_call()
      when 'founder'        then (select user_id from users where role = 'founder' and is_active order by created_at limit 1)
    end,
    (select user_id from users where role = 'founder' and is_active order by created_at limit 1)
  )
$$;


-- ---------------------------------------------------------------- lifecycle
-- One row per (account, trigger) episode. The partial unique index is what
-- stops a flag that fires, clears and fires again from being treated as one
-- long episode: only one may be open at a time, and a re-fire opens a new row
-- so the second episode is timed on its own.
create table if not exists escalations (
  escalation_id   uuid primary key default uuid_generate_v4(),
  account_id      text not null references accounts on delete cascade,
  trigger_key     text not null references escalation_routes,
  label           text,
  rung            int,
  opened_on       date not null,
  opened_at       timestamptz not null default now(),
  assigned_to     uuid references users,
  acknowledged_at timestamptz,
  acknowledged_by uuid references users,
  cleared_on      date,
  cleared_at      timestamptz,
  cleared_reason  text,
  -- Two rungs of the ladder are not backed by a computed flag: a customer
  -- raising a concern, and a founder being tagged in a customer group. A
  -- person reports those. They must therefore be exempt from the sync, which
  -- would otherwise close them on its next run for the entirely correct
  -- reason that no flag is firing.
  manual          boolean not null default false,
  raised_by       uuid references users,
  note            text
);

alter table escalations add column if not exists manual boolean not null default false;
alter table escalations add column if not exists raised_by uuid references users;
alter table escalations add column if not exists note text;

create unique index if not exists uq_escalation_open
  on escalations (account_id, trigger_key) where cleared_on is null;
create index if not exists idx_escalation_assignee
  on escalations (assigned_to) where cleared_on is null;
create index if not exists idx_escalation_opened on escalations (opened_on);


-- Reconcile the table against the flags. Opens what is firing and unowned,
-- closes what has stopped firing. Returns the two counts so a caller can say
-- what happened rather than guessing.
--
-- Deliberately NOT a trigger. The flags are a view over a fold, so there is
-- no row to hang a trigger on; and a scheduled job would make the table drift
-- from the flags between runs. Reconciling on read means the two can never
-- disagree by more than one request.
drop function if exists fn_sync_escalations();
create function fn_sync_escalations()
  returns table (opened int, closed int, reassigned int) language plpgsql as
$$
declare
  v_opened int := 0;
  v_closed int := 0;
  v_moved  int := 0;
  v_today  date := fn_clock();
begin
  -- close first, so a flag that cleared and re-fired within one sync opens a
  -- fresh episode rather than keeping the old one alive
  with gone as (
    update escalations e
       set cleared_on = v_today, cleared_at = now(), cleared_reason = 'flag cleared'
     where e.cleared_on is null
       and not e.manual
       and not exists (
             select 1 from v_attention a
              where a.account_id = e.account_id and a.trigger_key = e.trigger_key)
    returning 1)
  select count(*) into v_closed from gone;

  with fresh as (
    insert into escalations
      (account_id, trigger_key, label, rung, opened_on, assigned_to)
    select a.account_id, a.trigger_key, r.label, r.rung, v_today,
           fn_escalation_assignee(a.account_id, r.assign_rule)
      from v_attention a
      join escalation_routes r on r.trigger_key = a.trigger_key
     where not exists (
             select 1 from escalations e
              where e.account_id = a.account_id
                and e.trigger_key = a.trigger_key
                and e.cleared_on is null)
    returning 1)
  select count(*) into v_opened from fresh;

  -- Re-route what the rule now resolves differently. Two cases make this
  -- necessary rather than tidy: an escalation opened while nobody was on
  -- call fell back to the founder and would otherwise sit with them for
  -- good, and an account that changes owner would keep escalating to the
  -- person who used to hold it.
  --
  -- Acknowledged rows are left alone. Once somebody has said "mine", moving
  -- it out from under them loses the one fact the ladder exists to record.
  with moved as (
    update escalations e
       set assigned_to = fn_escalation_assignee(e.account_id, r.assign_rule)
      from escalation_routes r
     where r.trigger_key = e.trigger_key
       and e.cleared_on is null
       and e.acknowledged_at is null
       and e.assigned_to is distinct from
           fn_escalation_assignee(e.account_id, r.assign_rule)
    returning 1)
  select count(*) into v_moved from moved;

  return query select v_opened, v_closed, v_moved;
end $$;


-- ---------------------------------------------------------------- the queue
-- What an on-call or an owner opens. Age is measured against fn_clock() so it
-- means the same thing as every other day count in the system.
-- Dropped rather than replaced: `create or replace view` cannot add a column
-- in the middle, and this one has grown twice already.
drop view if exists v_escalations_open;
create view v_escalations_open as
select
  e.escalation_id,
  e.account_id,
  e.trigger_key,
  e.label,
  e.rung,
  e.opened_on,
  (fn_clock() - e.opened_on)                          as age_days,
  e.assigned_to,
  u.full_name                                         as assignee,
  u.role                                              as assignee_role,
  e.acknowledged_at,
  ua.full_name                                        as acknowledged_by_name,
  e.manual,
  e.note,
  r.routes_to,
  r.due_within,
  r.why,
  c.brand,
  c.plan_value,
  c.priority,
  c.risk,
  c.stuck_at,
  c.stuck_with,
  c.next_action,
  c.internal_owner_id,
  -- Overdue means past the rung's own promise, not past some global SLA.
  -- 'weekly' rungs get seven days; everything else is same day.
  case when (fn_clock() - e.opened_on) >
            (case when r.due_within = 'weekly' then 7 else 0 end)
       then true else false end                       as overdue
from escalations e
join escalation_routes r on r.trigger_key = e.trigger_key
join v_account_computed c on c.account_id = e.account_id
left join users u  on u.user_id = e.assigned_to
left join users ua on ua.user_id = e.acknowledged_by
where e.cleared_on is null;
