-- ---------------------------------------------------------------------------
-- Authorisation, gate enforcement, and the views people actually look at.
--
-- Authorisation is here rather than in the application for one reason: rows a
-- caller may not see are never fetched, so no question, however it is phrased
-- and whatever the model does with it, can surface them. An `if role ==` in
-- the API is a filter; this is a boundary.
-- ---------------------------------------------------------------------------

-- ---------------------------------------------------------------- who sees what
create or replace function fn_authorized_accounts(p_user uuid)
  returns table (account_id text) language sql stable as
$$
  select a.account_id
    from accounts a
    join users u on u.user_id = p_user and u.is_active
   where u.role = 'founder'
      or (u.role = 'onboarding_manager' and a.internal_owner_id = u.user_id)
      or (u.role = 'sales_poc'          and a.sales_poc_id      = u.user_id)
$$;

-- The tracker, scoped. Every read path goes through this, including the
-- model's: it is given rows, never a query.
create or replace function fn_tracker(p_user uuid)
  returns setof v_account_computed language sql stable as
$$
  select c.* from v_account_computed c
   where c.account_id in (select account_id from fn_authorized_accounts(p_user))
$$;

-- ---------------------------------------------------------------- who writes what
-- Sales own the two commercial columns and nothing else. An OM owns every
-- field on their own accounts. The founder owns everything. Returning a
-- reason rather than a boolean means the UI can say why a control is
-- disabled instead of just greying it out.
create or replace function fn_write_refusal(
    p_user uuid, p_account text, p_field text)
  returns text language plpgsql stable as
$$
declare
  u users%rowtype;
  a accounts%rowtype;
begin
  select * into u from users where user_id = p_user and is_active;
  if not found then return 'No such active user'; end if;

  select * into a from accounts where account_id = p_account;
  if not found then return 'No such account'; end if;

  if u.role = 'founder' then return null; end if;

  if u.role = 'onboarding_manager' then
    if a.internal_owner_id is distinct from u.user_id then
      return 'That account belongs to another onboarding manager';
    end if;
    return null;
  end if;

  if u.role = 'sales_poc' then
    if a.sales_poc_id is distinct from u.user_id then
      return 'You are not the sales POC on that account';
    end if;
    if p_field not in ('pricing_stage', 'sales_last_touch', 'conversion',
                       'review_outcome') then
      return 'Sales may only update the commercial columns';
    end if;
    return null;
  end if;

  return 'Unknown role';
end $$;

-- ---------------------------------------------------------------- gates
-- The workbook's note: "This workbook DETECTS the violation; it does not
-- prevent the entry. A hard gate needs a form or an app and is the next build
-- step." This is that gate.
--
-- Returns null when the write is allowed, or the reason it is refused. A
-- 'Not Applicable' upstream switches the branch off rather than blocking it:
-- a customer who never bought WhatsApp is not stuck behind a WhatsApp gate.
create or replace function fn_gate_refusal(
    p_account text, p_field text, p_value text)
  returns text language plpgsql stable as
$$
declare
  g record;
  upstream text;
begin
  -- Only a value that asserts progress can be gated. Clearing a field, or
  -- marking it Not Applicable, never is.
  if p_value is null or p_value in ('', 'No', 'Not Applicable', '0') then
    return null;
  end if;

  for g in
    select * from gates where p_field = any(downstream_fields)
  loop
    select v.fields ->> g.upstream_field into upstream
      from v_account_fields v where v.account_id = p_account;

    if coalesce(upstream, '') not in ('Yes', 'Not Applicable', 'Live')
       and coalesce(upstream, '') !~ '^[1-9][0-9]*$' then
      return format(
        '%s is not satisfied: %s. Held by %s, SLA %sh. %s',
        g.gate, g.requires, g.held_by, g.sla_hours, coalesce(g.chase_rule, ''));
    end if;
  end loop;

  return null;
end $$;

-- ---------------------------------------------------------------- attention
-- Flags become routed work. Five of the seven escalation triggers are already
-- computed columns, so they fire without anybody noticing them - which is the
-- whole point, since detection currently relies on a customer complaining.
create or replace view v_attention as
select
  c.account_id,
  c.brand,
  c.internal_owner_id,
  c.priority,
  c.next_action,
  c.risk,
  c.stuck_at,
  c.stuck_with,
  t.trigger_key,
  t.label,
  e.routes_to,
  e.due_within
from v_account_computed c
cross join lateral (
  values
    ('f1_expired',         c.f1_expired),
    ('f2_stale',           c.f2_stale),
    ('f3_review_overdue',  c.f3_review_overdue),
    ('f4_no_value_d7',     c.f4_no_value_d7),
    ('f5_escalation',      c.f5_escalation),
    ('f6_no_fwd_date',     c.f6_no_fwd_date),
    ('f7_value_unclaimed', c.f7_value_unclaimed),
    ('f8_unowned_blocker', c.f8_unowned_blocker),
    ('f9_date_error',      c.f9_date_error),
    ('f10_open_questions', c.f10_open_questions)
) as t(trigger_key, label)
left join escalation_routes e on e.trigger_key = t.trigger_key
where coalesce(t.label, '') <> '';

-- A manager's day, in order. Everything above the line is work; the rest is
-- the account being on plan, which is the number a founder actually wants to
-- watch going up.
create or replace function fn_my_day(p_user uuid)
  returns table (
    account_id text, brand text, priority text, next_action text,
    risk text, stuck_at text, stuck_with text, flags bigint)
  language sql stable as
$$
  select c.account_id, c.brand, c.priority, c.next_action,
         c.risk, c.stuck_at, c.stuck_with,
         (select count(*) from v_attention a where a.account_id = c.account_id)
    from v_account_computed c
   where c.account_id in (select account_id from fn_authorized_accounts(p_user))
     and c.priority <> '11 On plan'
   order by c.priority, c.risk desc
$$;

-- ---------------------------------------------------------------- comments on flags
-- What the founder sees next to a red row: the manager's own explanation,
-- attached to the specific flag rather than to the account in general.
create or replace view v_flag_comments as
select
  a.account_id, a.trigger_key, a.label, a.priority, a.risk,
  cm.body, cm.created_at, u.full_name as author, u.role as author_role
from v_attention a
left join comments cm
       on cm.account_id = a.account_id
      and cm.subject_type = 'flag'
      and cm.subject_ref = a.trigger_key
left join users u on u.user_id = cm.author_id;
