-- ---------------------------------------------------------------------------
-- The 22 computed columns.
--
-- Translated from the workbook's own formulas, deliberately line by line, so
-- they can be diffed against it. scripts/verify_computed.py checks all 60
-- accounts x 22 columns against the values Excel itself cached - 1320
-- assertions the system cannot grade itself on.
--
-- Two things about Excel that change the logic if ignored:
--   a blank text cell satisfies <> "Yes"   -> coalesce(x, '') <> 'Yes'
--   a blank number cell equals 0           -> coalesce(x, 0) = 0
--   a blank date is less than any date     -> (d is null or d < clock)
-- Every comparison below is explicit about which it means.
-- ---------------------------------------------------------------------------

create or replace view v_account_computed as
with f as (select * from v_account_flat),
clock as (select fn_clock() as today),

-- Step 1: the columns that others depend on. Split out because Expired,
-- Record Confidence and Day Of Trial are each referenced by several of the
-- flags below, and Postgres has no cell references.
base as (
  select f.*, c.today,

    -- BK Day Of Trial
    (c.today - f.trial_start)                                as day_of_trial,

    -- BJ Days Since Update
    case when f.last_cust_update is not null
         then c.today - f.last_cust_update end               as days_since_update,

    -- BL Expired?  in trial or extended, and the effective end has passed
    case when f.trial_status in ('In Trial', 'Extended')
          and (f.effective_end is null or f.effective_end < c.today)
         then 'EXPIRED' else '' end                          as expired

  from f cross join clock c
),

conf as (
  select b.*,
    -- BM Record Confidence. An explicit override wins. Otherwise: a Gap is
    -- claimed setup with no usage; Stale is a milestone that contradicts its
    -- own prerequisite while usage exists somewhere. The five contradiction
    -- patterns are the workbook's, unchanged.
    case
      when coalesce(b.confidence_override, '') <> '' then b.confidence_override
      when b.wa_status = 'Live'
       and coalesce(b.dashboard_active, '') <> 'Yes'
       and coalesce(b.conversations, 0) = 0                  then 'Gap'
      when (
            (b.dashboard_active = 'Yes'
              and coalesce(b.wa_number, '') not in ('Yes', 'Not Applicable'))
         or (b.dashboard_active = 'Yes'
              and coalesce(b.wa_status, '') not in ('Live', 'Not Applicable'))
         or ((coalesce(b.journeys_live, 0) > 0 or coalesce(b.broadcasts, 0) > 0)
              and coalesce(b.dns_shared, '') not in ('Yes', 'Not Applicable'))
         or (coalesce(b.app_installed, '') <> 'Yes'
              and (b.wa_status = 'Live' or b.dashboard_active = 'Yes'))
         or (b.chatbot_live = 'Yes' and coalesce(b.chatbot_review, '') <> 'Yes')
          )
          and (coalesce(b.conversations, 0) > 0
            or coalesce(b.journeys_live, 0) > 0
            or coalesce(b.broadcasts, 0) > 0
            or coalesce(b.integrations_live, 0) > 0
            or coalesce(b.revenue, 0) > 0)                   then 'Stale'
      else 'Verified'
    end                                                      as record_confidence
  from base b
),

derived as (
  select c.*,

    -- BN Stage
    case
      when c.trial_status = 'Converted'                      then 'Closed Won'
      when c.trial_status in ('Lost', 'Stalled')             then 'Closed'
      when coalesce(c.app_installed, '') <> 'Yes'            then '1 Kickoff'
      when coalesce(c.wa_status, '') not in ('Live', 'Not Applicable')
                                                             then '2 Integration'
      when coalesce(c.dashboard_active, '') not in ('Yes', 'Not Applicable')
                                                             then '3 Activation'
      when coalesce(c.revenue, 0) = 0                        then '4 Value Pending'
      else '5 Review Due'
    end                                                      as stage,

    -- BO Stuck At: the first unmet step, in the order the onboarding runs.
    -- 'Not Applicable' switches a whole branch off rather than blocking it.
    case
      when c.trial_status = 'Converted'                              then 'Complete'
      when coalesce(c.app_installed, '') <> 'Yes'                    then 'App install'
      when c.wa_status is distinct from 'Not Applicable'
       and coalesce(c.wa_group, '') <> 'Yes'                         then 'WhatsApp group'
      when c.wa_status is distinct from 'Not Applicable'
       and coalesce(c.wa_number, '') <> 'Yes'                        then 'WhatsApp number'
      when c.wa_status is distinct from 'Not Applicable'
       and coalesce(c.wa_status, '') <> 'Live'                       then 'WhatsApp go-live'
      when c.dashboard_active is distinct from 'Not Applicable'
       and coalesce(c.dashboard_active, '') <> 'Yes'                 then 'Support dashboard'
      when c.dashboard_active is distinct from 'Not Applicable'
       and coalesce(c.agents_added, '') <> 'Yes'                     then 'Support agents'
      when c.dashboard_active is distinct from 'Not Applicable'
       and coalesce(c.support_training, '') <> 'Yes'                 then 'Support training'
      when coalesce(c.platform_access, '') <> 'Yes'                  then 'Platform access'
      when coalesce(c.flows_audited, '') <> 'Yes'                    then 'Flows audit'
      when coalesce(c.journeys_migrated, '') <> 'Yes'                then 'Journey migration'
      when c.dns_shared is distinct from 'Not Applicable'
       and coalesce(c.dns_shared, '') <> 'Yes'                       then 'Email DNS sent'
      when c.dns_shared is distinct from 'Not Applicable'
       and coalesce(c.dns_added, '') <> 'Yes'                        then 'Email DNS added'
      when c.dns_shared is distinct from 'Not Applicable'
       and coalesce(c.email_verified, '') <> 'Yes'                   then 'Email verification'
      when c.dns_shared is distinct from 'Not Applicable'
       and coalesce(c.warmup_plan, '') <> 'Yes'                      then 'Warmup plan sent'
      when c.dns_shared is distinct from 'Not Applicable'
       and coalesce(c.warmup_started, '') <> 'Yes'                   then 'Warmup start'
      when c.mktg_training is distinct from 'Not Applicable'
       and coalesce(c.mktg_training, '') <> 'Yes'                    then 'Marketing training'
      when c.chatbot_live is distinct from 'Not Applicable'
       and coalesce(c.chatbot_reqs, '') <> 'Yes'                     then 'Chatbot brief'
      when c.chatbot_live is distinct from 'Not Applicable'
       and coalesce(c.chatbot_review, '') <> 'Yes'                   then 'Chatbot review'
      when c.chatbot_live is distinct from 'Not Applicable'
       and coalesce(c.chatbot_live, '') <> 'Yes'                     then 'Chatbot go-live'
      when coalesce(c.integrations_req, 0) > 0
       and coalesce(c.integrations_live, 0) < coalesce(c.integrations_req, 0)
                                                                     then 'Integrations'
      else 'Nothing outstanding'
    end                                                      as stuck_at,

    -- BQ Go-Live Readiness
    case
      when coalesce(c.revenue, 0) > 0                        then 'Live + Revenue'
      when coalesce(c.journeys_live, 0) > 0
        or coalesce(c.conversations, 0) > 0                  then 'Live'
      when c.dashboard_active = 'Yes'                        then 'Setup Only'
      else 'Not Live'
    end                                                      as go_live_readiness

  from conf c
),

sla as (
  select d.*,
    -- BR SLA. An expired trial is a breach on its own; so is a week-old
    -- blocker or a second escalation.
    case
      when d.expired = 'EXPIRED'                             then 'Breached'
      when coalesce(d.blocker_age, 0) >= 7
        or coalesce(d.escalations, 0) >= 2                   then 'Breached'
      when coalesce(d.blocker_age, 0) >= 3
        or coalesce(d.escalations, 0) >= 1
        or d.record_confidence = 'Stale'                     then 'At Risk'
      else 'On Track'
    end                                                      as sla
  from derived d
),

flags as (
  select s.*,
    case when s.sla = 'Breached' then 'Red'
         when s.sla = 'At Risk'  then 'Amber'
         else 'Green' end                                    as risk,

    s.expired                                                as f1_expired,

    case when s.record_confidence = 'Stale' then 'STALE' else '' end
                                                             as f2_stale,

    -- A review that was never booked counts as overdue, matching the sheet:
    -- a blank due date is less than the clock.
    case when coalesce(s.review_done, '') <> 'Yes'
          and (s.review_due is null or s.review_due < s.today)
         then 'Review overdue' else '' end                   as f3_review_overdue,

    case when s.trial_status not in ('Converted', 'Lost', 'Stalled')
          and coalesce(s.revenue, 0) = 0
          and coalesce(s.first_value_sent, '') <> 'Yes'
          and s.day_of_trial > 7
         then 'No value by D7' else '' end                   as f4_no_value_d7,

    case when coalesce(s.escalations, 0) >= 1
         then 'Esc ' || s.escalations::int::text else '' end as f5_escalation,

    case when s.next_cust_update is null or s.next_cust_update < s.today
         then 'No fwd date' else '' end                      as f6_no_fwd_date,

    case when coalesce(s.revenue, 0) > 0
          and coalesce(s.first_value_sent, '') <> 'Yes'
         then 'Tell them' else '' end                        as f7_value_unclaimed,

    case when coalesce(s.blocker_reason, '') <> ''
          and coalesce(s.blocker_owner, '') = ''
         then 'Unowned' else '' end                          as f8_unowned_blocker,

    case when s.wa_live_date is not null and s.wa_live_date > s.today
         then 'Date error' else '' end                       as f9_date_error,

    case when coalesce(s.open_questions, 0) >= 5
         then '5+ open Qs' else '' end                       as f10_open_questions
  from sla s
)

select
  fl.*,
  so.owner                                                   as stuck_with,

  -- CD Priority: the first flag that fires, in the workbook's order. The
  -- order is the operating decision - it is what an OM works top-down.
  case
    when fl.f1_expired          <> '' then '1 Expired'
    when fl.f2_stale            <> '' then '2 Stale record'
    when fl.f3_review_overdue   <> '' then '3 Review overdue'
    when fl.f4_no_value_d7      <> '' then '4 No value'
    when fl.f7_value_unclaimed  <> '' then '5 Claim value'
    when fl.f10_open_questions  <> '' then '6 Open questions'
    when fl.f5_escalation       <> '' then '7 Escalation'
    when fl.f8_unowned_blocker  <> '' then '8 Unowned blocker'
    when fl.f9_date_error       <> '' then '9 Date error'
    when fl.f6_no_fwd_date      <> '' then '10 No next date'
    else '11 On plan'
  end                                                        as priority,

  -- CE Next Action: the sentence paired with that flag.
  case
    when fl.f1_expired          <> '' then 'Book go/no-go call today'
    when fl.f2_stale            <> '' then 'Reconcile record against reality'
    when fl.f3_review_overdue   <> '' then 'Re-book review call within 24h'
    when fl.f4_no_value_d7      <> '' then 'Save list: force a value event'
    when fl.f7_value_unclaimed  <> '' then 'Send first-value message'
    when fl.f10_open_questions  <> '' then 'Clear the open questions, oldest first'
    when fl.f5_escalation       <> '' then 'Own in #onboarding-escalations'
    when fl.f8_unowned_blocker  <> '' then 'Name an owner on both sides today'
    when fl.f9_date_error       <> '' then 'Reconcile an event dated after the clock'
    when fl.f6_no_fwd_date      <> '' then 'Give the customer a date'
    else 'On plan'
  end                                                        as next_action

from flags fl
left join step_owners so on so.step = fl.stuck_at;
