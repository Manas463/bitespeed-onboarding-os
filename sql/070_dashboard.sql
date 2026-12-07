-- ---------------------------------------------------------------------------
-- The KPI dashboard.
--
-- Two questions, kept apart on purpose:
--
--   Is the record true?   Stale records, missing forward dates, expired
--                         trials still marked live, staleness of contact.
--   Is the system used?   Accounts on plan, unowned blockers, and how long an
--                         escalation sits before somebody picks it up.
--
-- The second set is the one that matters. The first can be made to look good
-- by tidying the sheet; only the second moves when somebody actually works
-- the list. A dashboard that shows stale records falling while accounts on
-- plan stays flat is showing you people cleaning the record, not fixing the
-- accounts, and the two panels sit side by side so that is visible.
--
-- Every KPI carries a count AND a value at risk. Weighting by rupees is how
-- the largest exposure surfaces without a segment-specific process: three
-- Enterprise accounts outrank eight small ones on money, and the list says so
-- without anybody having to filter by segment.
-- ---------------------------------------------------------------------------

-- ---------------------------------------------------------------- the KPIs
-- Parameterised by user so a manager sees their own book and the founder sees
-- all 60. Scoping goes through fn_authorized_accounts like everything else;
-- there is no separate "dashboard permission".
create or replace function fn_kpis(p_user uuid)
  returns table (
    kpi_key text, panel text, label text, n bigint, value_at_risk numeric,
    target text, direction text, denominator bigint)
  language sql stable as
$$
with scope as (
  select c.* from v_account_computed c
   where c.account_id in (select account_id from fn_authorized_accounts(p_user))
), total as (
  select count(*) as n, coalesce(sum(plan_value), 0) as v from scope
), ack as (
  -- Median days from an escalation opening to somebody acknowledging it.
  -- Open and unacknowledged rows count at their current age, otherwise a
  -- queue nobody touches reports a flattering median of nothing.
  select percentile_cont(0.5) within group (
           order by case
             when e.acknowledged_at is not null
               then greatest(e.acknowledged_at::date - e.opened_on, 0)
             else greatest(fn_clock() - e.opened_on, 0) end) as d
    from escalations e
    join accounts a on a.account_id = e.account_id
   where a.account_id in (select account_id from fn_authorized_accounts(p_user))
     and (e.cleared_on is null or e.cleared_on >= fn_clock() - 30)
), clear as (
  -- Median days from opening to clearing, over episodes that actually closed
  -- in the last 30 days. Open ones are excluded here because an episode with
  -- no end has no duration; the acknowledge metric above is the one that
  -- refuses to let a stale queue hide.
  select percentile_cont(0.5) within group (
           order by greatest(e.cleared_on - e.opened_on, 0)) as d
    from escalations e
   where e.cleared_on is not null
     and e.cleared_on >= fn_clock() - 30
     and e.account_id in (select account_id from fn_authorized_accounts(p_user))
)
select * from (values
  -- ---------------- panel 1: is the record true
  ('f2_stale', 'record', 'Records contradicting their prerequisite',
   (select count(*) from scope where f2_stale <> ''),
   (select coalesce(sum(plan_value),0) from scope where f2_stale <> ''),
   'Zero', 'down', (select n from total)),

  ('f6_no_fwd_date', 'record', 'Accounts with no forward update date',
   (select count(*) from scope where f6_no_fwd_date <> ''),
   (select coalesce(sum(plan_value),0) from scope where f6_no_fwd_date <> ''),
   'Zero', 'down', (select n from total)),

  ('f1_expired', 'record', 'Expired trials still marked live',
   (select count(*) from scope where f1_expired <> ''),
   (select coalesce(sum(plan_value),0) from scope where f1_expired <> ''),
   'Zero', 'down', (select n from total)),

  ('stale_contact', 'record', 'Accounts not updated in over 7 days',
   (select count(*) from scope where coalesce(days_since_update, 999) > 7),
   (select coalesce(sum(plan_value),0) from scope where coalesce(days_since_update, 999) > 7),
   'Zero', 'down', (select n from total)),

  -- ---------------- panel 2: is the system used
  ('on_plan', 'used', 'Accounts on plan, nothing outstanding',
   (select count(*) from scope where priority = '11 On plan'),
   (select coalesce(sum(plan_value),0) from scope where priority = '11 On plan'),
   'Rising', 'up', (select n from total)),

  ('f8_unowned_blocker', 'used', 'Blockers with nobody named against them',
   (select count(*) from scope where f8_unowned_blocker <> ''),
   (select coalesce(sum(plan_value),0) from scope where f8_unowned_blocker <> ''),
   'Zero', 'down', (select n from total)),

  ('esc_open', 'used', 'Escalations open right now',
   (select count(*) from escalations e where e.cleared_on is null
      and e.account_id in (select account_id from fn_authorized_accounts(p_user))),
   (select coalesce(sum(s.plan_value),0) from escalations e join scope s on s.account_id = e.account_id
     where e.cleared_on is null),
   'Falling', 'down', (select n from total)),

  ('esc_unack', 'used', 'Open escalations nobody has acknowledged',
   (select count(*) from escalations e where e.cleared_on is null and e.acknowledged_at is null
      and e.account_id in (select account_id from fn_authorized_accounts(p_user))),
   (select coalesce(sum(s.plan_value),0) from escalations e join scope s on s.account_id = e.account_id
     where e.cleared_on is null and e.acknowledged_at is null),
   'Zero', 'down', (select n from total)),

  ('ack_days', 'used', 'Median days from a flag firing to acknowledgement',
   (select coalesce(round(d), 0)::bigint from ack), null::numeric,
   'Under 1', 'down', null::bigint),

  ('clear_days', 'used', 'Median days from firing to cleared, last 30 days',
   (select coalesce(round(d), 0)::bigint from clear), null::numeric,
   'Under its gate SLA', 'down', null::bigint),

  -- ---------------- value, always alongside
  ('value_unclaimed', 'used', 'Value earned and never claimed',
   (select count(*) from scope where f7_value_unclaimed <> ''),
   (select coalesce(sum(revenue),0) from scope where f7_value_unclaimed <> ''),
   'Zero', 'down', (select n from total))
) as t(kpi_key, panel, label, n, value_at_risk, target, direction, denominator)
$$;


-- ---------------------------------------------------------------- exposure
-- Unconverted value by segment. This is the Enterprise question answered by
-- weight rather than by a segment-specific rule: if the pattern is real it
-- keeps appearing at the top of this list on a growing base, and that is when
-- a segment decision becomes defensible.
create or replace function fn_exposure(p_user uuid)
  returns table (segment text, accounts bigint, undecided bigint,
                 book_value numeric, unconverted numeric)
  language sql stable as
$$
  select
    coalesce(c.segment, 'Unknown')                                     as segment,
    count(*)                                                           as accounts,
    count(*) filter (where c.trial_status not in
                           ('Converted','Lost','Stalled'))             as undecided,
    coalesce(sum(c.plan_value), 0)                                     as book_value,
    coalesce(sum(c.plan_value) filter
             (where c.trial_status is distinct from 'Converted'), 0)   as unconverted
  from v_account_computed c
  where c.account_id in (select account_id from fn_authorized_accounts(p_user))
  group by 1
  order by 5 desc
$$;


-- ---------------------------------------------------------------- the trend
-- A snapshot table rather than a retrospective fold.
--
-- The honest reason: the log CAN be folded to a past date, but every one of
-- the 3,222 import rows carries the same observed_on, so a fold to any date
-- before the import returns nothing and a fold to any date after it returns
-- today's answer. There is no history to recover. What there is, is history
-- from here on, so this records one row per KPI per clock day and the trend
-- builds forward. A panel with two points on it is honest; a reconstructed
-- line would not be.
create table if not exists kpi_snapshots (
  as_of    date not null,
  kpi_key  text not null,
  n        bigint,
  value    numeric,
  taken_at timestamptz not null default now(),
  primary key (as_of, kpi_key)
);

-- Founder scope, so the series is the whole book and does not change shape
-- when a different person happens to load the page. Re-running on the same
-- clock day overwrites rather than duplicating.
create or replace function fn_snapshot_kpis()
  returns int language plpgsql as
$$
declare
  v_founder uuid;
  v_n int;
begin
  select user_id into v_founder
    from users where role = 'founder' and is_active order by created_at limit 1;
  if v_founder is null then return 0; end if;

  insert into kpi_snapshots (as_of, kpi_key, n, value)
  select fn_clock(), k.kpi_key, k.n, k.value_at_risk from fn_kpis(v_founder) k
  on conflict (as_of, kpi_key) do update
    set n = excluded.n, value = excluded.value, taken_at = now();

  get diagnostics v_n = row_count;
  return v_n;
end $$;

create or replace view v_kpi_trend as
select kpi_key, as_of, n, value
  from kpi_snapshots
 order by kpi_key, as_of;
