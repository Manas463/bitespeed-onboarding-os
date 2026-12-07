-- ---------------------------------------------------------------------------
-- Retrieval, scoped the same way everything else is.
--
-- The chat box can only ever quote evidence from accounts the asker is
-- allowed to open. That is enforced here, by joining to
-- fn_authorized_accounts, and not by telling the model to behave: a passage
-- the caller may not see is never fetched, so no phrasing of a question can
-- shake it loose.
--
-- 1536 dimensions, not 3072. gemini-embedding-001 is trained so a truncated
-- vector stays meaningful, pgvector will not index anything above 2,000
-- dimensions, and halving the width costs almost no recall. Changed while
-- `chunks` was still empty, which is the only cheap time to change it.
-- ---------------------------------------------------------------------------

alter table chunks drop column if exists embedding;
alter table chunks add column if not exists embedding vector(1536);

-- What this chunk is a chunk OF, so an answer can say where it got something.
alter table chunks add column if not exists source_ref text;
alter table chunks add column if not exists occurred_on date;
alter table chunks add column if not exists author text;
alter table chunks add column if not exists digest text;      -- dedupe key

create unique index if not exists uq_chunks_digest on chunks (digest)
  where digest is not null;

-- Exact search. Below a few tens of thousands of chunks this beats an
-- approximate index, and an approximate index would need its own rebuild
-- schedule. When it stops being true the fix is one `create index ... hnsw`.
create or replace function fn_search_chunks(
    p_user uuid, p_query vector(1536), p_k int default 8,
    p_account text default null, p_min numeric default 0.0)
  returns table (
    chunk_id uuid, account_id text, kind text, content text,
    source_ref text, occurred_on date, author text, similarity numeric)
  language sql stable as
$$
  select c.chunk_id, c.account_id, c.kind, c.content,
         c.source_ref, c.occurred_on, c.author,
         round((1 - (c.embedding <=> p_query))::numeric, 4) as similarity
    from chunks c
   where c.embedding is not null
     and (c.account_id is null
          or c.account_id in (select account_id from fn_authorized_accounts(p_user)))
     and (p_account is null or c.account_id = p_account)
     and (1 - (c.embedding <=> p_query)) >= p_min
   order by c.embedding <=> p_query
   limit greatest(p_k, 1)
$$;
