-- Run once in the Supabase SQL Editor for account-based sync.
-- SUPABASE_KEY on the server must be the service_role key and must never be
-- placed in the Flutter app or committed to the repository.
create table if not exists public.account_sync_state (
  uid text primary key,
  data jsonb not null,
  updated_at timestamptz not null default now()
);

alter table public.account_sync_state enable row level security;
revoke all on table public.account_sync_state from anon, authenticated;
grant all on table public.account_sync_state to service_role;

-- Create a private Storage bucket named "account-photos" from the Supabase
-- dashboard. The backend uses the server-only service_role key to access it.
