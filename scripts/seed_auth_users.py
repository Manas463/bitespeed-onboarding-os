#!/usr/bin/env python3
"""
Give every person in `users` a Supabase Auth login.

The password comes from DEMO_PASSWORD, or is generated and printed once and
written nowhere. Run it again after adding a person; it is idempotent.

Usage: python scripts/seed_auth_users.py
"""
from __future__ import annotations

import os
import pathlib
import secrets
import sys

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

ROOT = pathlib.Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def main() -> None:
    url = os.environ.get("SUPABASE_DB_URL")
    if not url:
        sys.exit("SUPABASE_DB_URL is not set. See docs/SETUP.md.")

    password = os.environ.get("DEMO_PASSWORD") or secrets.token_urlsafe(9)
    generated = not os.environ.get("DEMO_PASSWORD")

    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.execute("create extension if not exists pgcrypto")
        people = conn.execute(
            "select email, full_name, role from users where is_active order by role"
        ).fetchall()
        if not people:
            sys.exit("No rows in `users`. Apply sql/030_users.sql first.")

        for p in people:
            # auth.users has a PARTIAL unique index on email, which ON CONFLICT
            # cannot target. Delete and re-insert instead.
            conn.execute("delete from auth.users where email = %s", (p["email"],))
            conn.execute("""
                insert into auth.users (
                  instance_id, id, aud, role, email, encrypted_password,
                  email_confirmed_at, created_at, updated_at,
                  raw_app_meta_data, raw_user_meta_data, is_sso_user,
                  -- GoTrue scans these into Go strings, which cannot hold NULL.
                  -- Left unset they default to NULL and every password login
                  -- is rejected as "Invalid credentials" with a hash that is
                  -- perfectly correct. They must be empty strings.
                  confirmation_token, recovery_token, email_change,
                  email_change_token_new, email_change_token_current,
                  phone_change, phone_change_token, reauthentication_token
                ) values (
                  '00000000-0000-0000-0000-000000000000', gen_random_uuid(),
                  'authenticated', 'authenticated', %s, crypt(%s, gen_salt('bf')),
                  now(), now(), now(),
                  '{"provider":"email","providers":["email"]}'::jsonb,
                  jsonb_build_object('full_name', %s::text, 'role', %s::text),
                  false,
                  '', '', '', '', '', '', '', ''
                )
            """, (p["email"], password, p["full_name"], p["role"]))

            conn.execute("""
                insert into auth.identities (
                  provider_id, user_id, identity_data, provider,
                  last_sign_in_at, created_at, updated_at
                )
                select u.id::text, u.id,
                       jsonb_build_object('sub', u.id::text, 'email', u.email),
                       'email', now(), now(), now()
                  from auth.users u where u.email = %s
            """, (p["email"],))

        # Anyone seeded earlier who is no longer in `users` loses their login.
        conn.execute("""
            delete from auth.users
             where email not in (select email from users where is_active)
               and email like '%@%'
               and raw_user_meta_data ? 'role'
        """)
        conn.commit()

    print(f"{len(people)} logins seeded:\n")
    for p in people:
        print(f"  {p['email']:<34} {p['role']}")
    if generated:
        print(f"\nPassword (shown once, stored nowhere): {password}")
        print("Set DEMO_PASSWORD in .env to choose your own.")
    else:
        print("\nPassword: the DEMO_PASSWORD value in your .env")


if __name__ == "__main__":
    main()
