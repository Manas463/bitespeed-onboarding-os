-- ---------------------------------------------------------------------------
-- Incremental sheet sync.
--
-- The first version of this kept one row per cell: 60 accounts x 61 entered
-- columns = 3,660 rows, re-upserted on every push, and read back in full on
-- every pull. Both halves of that grow with accounts x columns, and neither
-- needed to: in a steady state a push changes a handful of cells and a pull
-- finds a handful of edits.
--
-- So the record of "what we last wrote" is now one row per account holding a
-- jsonb object of every column we pushed, computed ones included. 60 rows
-- instead of 4,980. The diff is then a dictionary comparison, and only the
-- cells that actually differ are sent to Google.
--
-- `sheet_layout` remembers the row order and the header row. The sheet is
-- addressed by position, so if either changes - a new account, a new column -
-- a cell-level diff would write to the wrong place. The push detects that and
-- rewrites the whole grid instead.
-- ---------------------------------------------------------------------------

-- Only drop the OLD per-cell shape. `migrate()` replays every file in order,
-- so an unconditional drop here would throw away the record of what we last
-- wrote every time a later migration is added - and the next push would
-- silently rewrite the whole grid to recover.
do $$ begin
  if exists (select 1 from information_schema.columns
              where table_name = 'sheet_sync' and column_name = 'pushed_value') then
    drop table sheet_sync;
  end if;
end $$;

create table if not exists sheet_sync (
  account_id text primary key references accounts on delete cascade,
  pushed     jsonb not null default '{}'::jsonb,   -- field_key -> exact text written
  pushed_at  timestamptz not null default now()
);

create table if not exists sheet_layout (
  sheet_tab  text primary key,
  accounts   text[] not null,      -- row order, top to bottom
  headers    text[] not null,      -- column order, left to right
  pushed_at  timestamptz not null default now()
);
