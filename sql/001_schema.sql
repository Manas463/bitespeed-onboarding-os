-- ---------------------------------------------------------------------------
-- BiteSpeed Onboarding OS — core schema
--
-- Shape of the thing: the tracker has 83 columns, of which 61 are facts
-- somebody observed and 22 are pure functions of those facts and the clock.
-- Only the 61 are stored. The 22 are a view (020_computed.sql), so they can
-- never disagree with the facts underneath them.
--
-- Nothing is updated in place. A field change is a row in account_field_log,
-- and current state is a fold over that log. That is what makes "WA Status
-- went Blocked -> Live on the 3rd, from Nidhi's note, quoting this sentence"
-- a stored fact rather than a reconstruction.
-- ---------------------------------------------------------------------------

create extension if not exists "uuid-ossp";
create extension if not exists vector;
create extension if not exists citext;

-- ---------------------------------------------------------------- enums
do $$ begin
  create type user_role as enum ('founder', 'onboarding_manager', 'sales_poc');
exception when duplicate_object then null; end $$;

do $$ begin
  -- Where a value came from. Carried on every row of the log so a disputed
  -- value can always be traced back to a person or a file.
  create type change_source as enum ('import', 'form', 'note', 'file', 'sheet');
exception when duplicate_object then null; end $$;

do $$ begin
  create type proposal_status as enum ('pending', 'accepted', 'edited', 'rejected');
exception when duplicate_object then null; end $$;

do $$ begin
  create type comment_subject as enum ('account', 'flag', 'field_change', 'gate_override');
exception when duplicate_object then null; end $$;

-- ---------------------------------------------------------------- settings
-- The sheet keys every computed column off a single Clock cell. Same here:
-- one row, and every derived column reads it. Change it and the whole
-- tracker re-computes, exactly as the workbook does.
create table if not exists settings (
  key    text primary key,
  value  text not null
);

insert into settings (key, value) values ('clock', '2026-05-31')
  on conflict (key) do nothing;

create or replace function fn_clock() returns date
  language sql stable as
$$ select (select value from settings where key = 'clock')::date $$;

-- ---------------------------------------------------------------- people
create table if not exists users (
  user_id     uuid primary key default uuid_generate_v4(),
  email       citext not null unique,
  full_name   text not null,
  role        user_role not null,
  is_active   boolean not null default true,
  created_at  timestamptz not null default now()
);

-- Two different people are called Rohan - one an onboarding manager, one a
-- sales POC. The tracker only ever stores a first name, so a name alone does
-- NOT identify a person. Resolution is therefore (name, role), and a bare
-- name that matches more than one active person resolves to null rather than
-- to the likelier of the two. Unassigned beats wrong.
create unique index if not exists uq_users_name_role
  on users (lower(full_name), role) where is_active;

create or replace function fn_resolve_person(p_name text, p_role user_role)
  returns uuid language sql stable as
$$
  -- Exactly one match, or nothing. There is no min() for uuid, hence the
  -- array; the intent is "refuse to choose between two people called Rohan".
  select case when count(*) = 1 then (array_agg(user_id))[1] end
    from users
   where is_active
     and lower(full_name) = lower(trim(p_name))
     and role = p_role
$$;

-- ---------------------------------------------------------------- accounts
-- Identity only: the things that do not change about an account. Everything
-- mutable lives in the log. The two owner columns are the exception - they
-- are duplicated here because authorisation filters on them on every query,
-- and a fold would make that a join on every row. Changes to them are still
-- written to the log, so the history is complete either way.
-- Deliberately narrow. Brand, segment, plan, plan value and trial start are
-- all *facts about* an account that can be corrected, so they live in the log
-- with everything else. Storing them here as well would create two places to
-- change them and one of them would eventually be wrong.
create table if not exists accounts (
  account_id        text primary key,            -- 'BS-TRIAL-001'
  internal_owner_id uuid references users,       -- the OM
  sales_poc_id      uuid references users,
  created_at        timestamptz not null default now(),
  created_by        uuid references users
);

create index if not exists idx_accounts_om    on accounts (internal_owner_id);
create index if not exists idx_accounts_sales on accounts (sales_poc_id);

-- ---------------------------------------------------------------- the registry
-- The tracker's columns as data, not as a table definition. Adding a column
-- to the sheet is an insert here, not a migration - which is what makes the
-- sheet, rather than this schema, the thing that defines the shape.
create table if not exists tracker_fields (
  field_key    text primary key,        -- wa_status
  sheet_col    text not null,           -- T
  header       text not null,           -- 'WA Status'
  data_type    text not null,           -- text | date | numeric | yesno | enum
  enum_values  text[],
  is_computed  boolean not null default false,
  ordinal      int not null,
  gate_for     text,                    -- field this one gates, if any
  notes        text
);

-- ---------------------------------------------------------------- the log
-- Append-only. One row per field change, ever. No updates, no deletes.
create table if not exists account_field_log (
  log_id        uuid primary key default uuid_generate_v4(),
  account_id    text not null references accounts on delete cascade,
  field_key     text not null references tracker_fields,
  seq           bigint not null,
  value         text,                   -- null means explicitly cleared
  observed_on   date not null,
  source        change_source not null,
  source_ref    text,                   -- filename, note id, sheet revision
  author_id     uuid references users,
  note          text,
  confidence    numeric(4,3),
  rationale     text,
  superseded    boolean not null default false,
  created_at    timestamptz not null default now(),
  unique (account_id, field_key, seq)
);

create index if not exists idx_log_account on account_field_log (account_id, field_key, seq desc);
create index if not exists idx_log_recent  on account_field_log (created_at desc);

create or replace function fn_next_seq(p_account text, p_field text)
  returns bigint language sql stable as
$$ select coalesce(max(seq), 0) + 1 from account_field_log
    where account_id = p_account and field_key = p_field $$;

-- ---------------------------------------------------------------- proposals
-- A proposed change that has not been accepted yet. This is the human input
-- channel: the model reads a note, proposes typed changes, and a person
-- accepts, edits or rejects each one. Nothing reaches the log unreviewed
-- unless it clears the confidence bar.
create table if not exists change_proposals (
  proposal_id    uuid primary key default uuid_generate_v4(),
  account_id     text not null references accounts on delete cascade,
  field_key      text not null references tracker_fields,
  current_value  text,
  proposed_value text,
  confidence     numeric(4,3),
  rationale      text,
  quote          text,                  -- the words that caused the proposal
  source         change_source not null,
  source_ref     text,
  author_id      uuid references users,
  status         proposal_status not null default 'pending',
  final_value    text,                  -- what the human actually accepted
  resolved_by    uuid references users,
  resolved_at    timestamptz,
  created_at     timestamptz not null default now()
);

create index if not exists idx_proposals_open
  on change_proposals (account_id) where status = 'pending';

-- ---------------------------------------------------------------- notes
-- What a person typed. Kept verbatim and forever, because every proposal
-- cites it and a citation to deleted text is worth nothing.
create table if not exists notes (
  note_id     uuid primary key default uuid_generate_v4(),
  account_id  text references accounts on delete cascade,
  author_id   uuid not null references users,
  body        text not null,
  kind        text not null default 'eod',   -- eod | adhoc | file
  occurred_on date not null,
  created_at  timestamptz not null default now()
);

-- ---------------------------------------------------------------- comments
-- A comment hangs off the specific thing it explains, so the founder reading
-- a red flag sees the manager's reason next to it rather than having to ask.
create table if not exists comments (
  comment_id   uuid primary key default uuid_generate_v4(),
  account_id   text not null references accounts on delete cascade,
  subject_type comment_subject not null,
  subject_ref  text,                    -- 'F5', a field_key, or a log_id
  author_id    uuid not null references users,
  body         text not null,
  created_at   timestamptz not null default now()
);

create index if not exists idx_comments_subject
  on comments (account_id, subject_type, subject_ref);

-- ---------------------------------------------------------------- playbook
-- The operating model, from the Playbook sheet. Data, not code: editing a
-- row here changes how the system behaves, exactly as the sheet's own note
-- says ("edit an owner here and the tracker follows").
create table if not exists step_owners (
  step   text primary key,
  owner  text not null                  -- Customer | BiteSpeed | Shared | External platform
);

create table if not exists gates (
  gate              text primary key,
  requires          text not null,      -- nothing downstream until...
  held_by           text not null,
  sla_hours         int not null,
  chase_rule        text,
  upstream_field    text,               -- the field that must be set
  downstream_fields text[]              -- fields refused while it is not
);

create table if not exists escalation_routes (
  trigger_key  text primary key,        -- 'F5' or 'stale_record'
  routes_to    text not null,
  due_within   text not null,
  why          text
);

create table if not exists cadence_rules (
  rule        text primary key,
  frequency   text not null,
  contains    text
);

create table if not exists stage_ownership (
  stage         text primary key,
  primary_owner text not null,
  supporting    text,
  handoff_rule  text
);

-- ---------------------------------------------------------------- gate overrides
-- A gate can be forced, but it costs a reason, and the reason surfaces in the
-- founder's report next to the record it explains. A gate that cannot be
-- overridden gets worked around outside the system, which is worse.
create table if not exists gate_overrides (
  override_id uuid primary key default uuid_generate_v4(),
  account_id  text not null references accounts on delete cascade,
  gate        text not null references gates,
  field_key   text not null references tracker_fields,
  reason      text not null,
  author_id   uuid not null references users,
  created_at  timestamptz not null default now()
);

-- ---------------------------------------------------------------- evidence + retrieval
-- Founder-only file ingestion. Same idea as the note path: every stored fact
-- can point at the sentence, page or timestamp it came from.
create table if not exists source_assets (
  asset_id    uuid primary key default uuid_generate_v4(),
  sha256      text not null unique,     -- re-uploading a file is a no-op
  filename    text not null,
  modality    text not null,
  uploaded_by uuid references users,
  created_at  timestamptz not null default now()
);

create table if not exists evidence_spans (
  evidence_id uuid primary key default uuid_generate_v4(),
  asset_id    uuid references source_assets on delete cascade,
  note_id     uuid references notes on delete cascade,
  quote       text not null,
  speaker     text,
  page        int,
  ts_seconds  numeric(10,2),
  created_at  timestamptz not null default now(),
  check (asset_id is not null or note_id is not null)
);

-- Links any stored row to the evidence behind it.
create table if not exists entity_evidence (
  entity_type text not null,            -- 'field_change' | 'comment'
  entity_id   uuid not null,
  evidence_id uuid not null references evidence_spans on delete cascade,
  primary key (entity_type, entity_id, evidence_id)
);

create table if not exists chunks (
  chunk_id    uuid primary key default uuid_generate_v4(),
  account_id  text references accounts on delete cascade,
  asset_id    uuid references source_assets on delete cascade,
  note_id     uuid references notes on delete cascade,
  kind        text not null,            -- source | knowledge
  content     text not null,
  embedding   vector(3072),
  created_at  timestamptz not null default now()
);

create index if not exists idx_chunks_account on chunks (account_id);

-- ---------------------------------------------------------------- sheet sync
-- Which revision of each cell the sheet last showed us, so a human edit can
-- be told apart from an echo of our own write.
create table if not exists sheet_sync (
  account_id   text not null references accounts on delete cascade,
  field_key    text not null references tracker_fields,
  pushed_value text,
  pushed_at    timestamptz not null default now(),
  primary key (account_id, field_key)
);
