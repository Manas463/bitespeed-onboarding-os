-- ---------------------------------------------------------------------------
-- The operating model, lifted from the Playbook sheet.
--
-- Its own note says it best: "This workbook DETECTS the violation; it does not
-- prevent the entry. A hard gate needs a form or an app and is the next build
-- step." These rows are that gate.
--
-- Kept as data rather than code so that editing a row changes behaviour, in
-- the same way the sheet promises ("edit an owner here and the tracker
-- follows").
-- ---------------------------------------------------------------------------

-- ---------------------------------------------------------------- step owners
-- Read by the Stuck With column. Note that WhatsApp go-live is owned by
-- neither side: it sits in Meta's approval queue, and the SLA views keep that
-- separate so nobody is marked red for a platform's latency.
insert into step_owners (step, owner) values
  ('App install',         'Customer'),
  ('WhatsApp group',      'BiteSpeed'),
  ('WhatsApp number',     'Customer'),
  ('WhatsApp go-live',    'External platform'),
  ('Support dashboard',   'BiteSpeed'),
  ('Support agents',      'Customer'),
  ('Support training',    'Shared'),
  ('Platform access',     'Customer'),
  ('Flows audit',         'BiteSpeed'),
  ('Journey migration',   'BiteSpeed'),
  ('Email DNS sent',      'BiteSpeed'),
  ('Email DNS added',     'Customer'),
  ('Email verification',  'Customer'),
  ('Warmup plan sent',    'BiteSpeed'),
  ('Warmup start',        'Customer'),
  ('Marketing training',  'Shared'),
  ('Chatbot brief',       'BiteSpeed'),
  ('Chatbot review',      'Customer'),
  ('Chatbot go-live',     'BiteSpeed'),
  ('Integrations',        'BiteSpeed')
on conflict (step) do update set owner = excluded.owner;

-- ---------------------------------------------------------------- gates
-- upstream_field must be satisfied before any downstream_fields may be set.
-- The sheet records the violation after the fact and calls the record Stale;
-- 63 such violations are in the source workbook. Enforced at the form, the
-- count is structurally zero.
insert into gates (gate, requires, held_by, sla_hours, chase_rule,
                   upstream_field, downstream_fields) values
  ('App installed', 'The app is installed', 'Customer', 24,
   'Kickoff call does not end until it is done',
   'app_installed', array['wa_status','dashboard_active']),

  ('WA number received', 'A number exists on the account', 'Customer', 48,
   'Chase every 48h. Day 7 is the escalation point',
   'wa_number', array['wa_status','dashboard_active']),

  ('WA Live', 'The number is approved and live', 'Meta / 360dialog', 48,
   'Platform latency logged separately from customer delay',
   'wa_status', array['dashboard_active']),

  ('Email DNS shared', 'The record sheet has been issued', 'BiteSpeed', 24,
   'Send the complete sheet up front',
   'dns_shared', array['journeys_live','broadcasts']),

  ('Email verified', 'Records added at the registrar', 'Customer', 72,
   'Registrar caps codes at 4-5 tries. Expect async, say so on the call',
   'email_verified', array['warmup_started']),

  ('Reputation sign-off', 'The consultant has cleared the domain',
   'BiteSpeed, one person', 48,
   'Publish queue depth. Add list size to sequence it',
   'warmup_plan', array['warmup_started']),

  ('Platform access', 'Access is granted', 'Customer', 48,
   'Book a shared screen session, do not ask for credentials',
   'platform_access', array['flows_audited','journeys_migrated']),

  ('Pricing', 'The pricing stage is recorded with a date', 'Sales', 72,
   'Aged like any other blocker. 60% of these trials extend',
   'pricing_stage', array[]::text[]),

  ('Chatbot review', 'The review is complete before the bot ships', 'Shared', 72,
   'Book the review slot when the flow is shared',
   'chatbot_review', array['chatbot_live'])
on conflict (gate) do update set
  requires = excluded.requires, held_by = excluded.held_by,
  sla_hours = excluded.sla_hours, chase_rule = excluded.chase_rule,
  upstream_field = excluded.upstream_field,
  downstream_fields = excluded.downstream_fields;

-- ---------------------------------------------------------------- escalation
-- Five of these are already computed columns, so they fire without anyone
-- noticing them. Each becomes a row in the attention queue with a named
-- destination rather than a flag somebody has to spot.
insert into escalation_routes (trigger_key, routes_to, due_within, why) values
  ('customer_concern', '#onboarding-escalations, named on-call', 'same day',
   'Friction becomes visible here and currently routes nowhere'),
  ('f2_stale', 'account owner', 'same day',
   'A milestone contradicting its prerequisite is an open item'),
  ('f10_open_questions', 'onboarding manager', 'same day',
   'Accounts above the five-question line'),
  ('f4_no_value_d7', 'CS lead', 'same day',
   'Activation after day 10 converts at 0% in this data'),
  ('f3_review_overdue', 'sales lead', 'same day',
   '19 of 48 due calls were missed'),
  ('f1_expired', 'booked go/no-go call', 'same day',
   'Accounts past a second deadline after burning an extension'),
  ('founder_tagged', 'weekly review, logged as process failure', 'weekly',
   'Currently the normal route, in 3 of 4 groups')
on conflict (trigger_key) do update set
  routes_to = excluded.routes_to, due_within = excluded.due_within,
  why = excluded.why;

-- ---------------------------------------------------------------- cadence
-- These generate each manager's daily list. "Forward date mandatory" is the
-- sharpest of them: 43 of 60 accounts fail it in the source workbook, which
-- is F6 firing on 72% of the book - not a list anyone works by hand.
insert into cadence_rules (rule, frequency, contains) values
  ('Proactive status', 'every 48 hours',
   'Status, next step, due date, what is needed from the customer'),
  ('Forward date mandatory', 'always',
   'No account sits without a future next-update date'),
  ('New blocker', 'same day',
   'What is blocked, who owns it, expected date. Before the customer asks'),
  ('Mutual success tracker', 'weekly', 'Refreshed and re-shared'),
  ('Value checkpoint', 'day 7',
   'A value event has happened, or the account joins the save list'),
  ('First value reached', 'same day',
   'Accounts that earned value and were never told'),
  ('Review call', 'day 10 to 12', 'A value story, not a feature tour')
on conflict (rule) do update set
  frequency = excluded.frequency, contains = excluded.contains;

-- ---------------------------------------------------------------- stages
insert into stage_ownership (stage, primary_owner, supporting, handoff_rule) values
  ('Kickoff', 'Onboarding Manager', 'Sales',
   'Handoff carries payment status and the booked review date'),
  ('Integration', 'Onboarding Manager', 'Product and Tech',
   'Blocker older than 3 days goes to the OM lead'),
  ('Email reputation', 'Email consultant', 'Onboarding Manager',
   'Sign-off within 48h of verification. Queue depth published weekly'),
  ('Activation', 'Onboarding Manager', 'CS',
   'No value event by day 7 goes to the CS lead'),
  ('Pricing', 'Sales', 'Onboarding Manager',
   'Logged as a stage with a date. Aged like a blocker'),
  ('Review and decision', 'Sales', 'Onboarding Manager',
   'Re-booked within 24h. Never scheduled after the trial end date'),
  ('Partner-managed', 'Onboarding Manager', 'Partner or reseller',
   'Partner gets tracker access and a named contact')
on conflict (stage) do update set
  primary_owner = excluded.primary_owner, supporting = excluded.supporting,
  handoff_rule = excluded.handoff_rule;
