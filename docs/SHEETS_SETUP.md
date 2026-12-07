# Google Sheets access — one-time setup

Ten minutes, mostly clicking. Nothing here goes into source: the key file is
gitignored and referenced by path from `.env`.

Why a service account rather than `gwscli` or OAuth: a service account needs no
browser consent and no token refresh, so a sync can run while you are
presenting. `gwscli` is OAuth-only by design — service-account key files are
explicitly not supported there.

---

## 1. Google Cloud project

[console.cloud.google.com](https://console.cloud.google.com) → project picker →
**New Project**. Name it anything (`bitespeed-os`). If you already have a
project, reuse it.

## 2. Enable the Sheets API

**APIs & Services → Library** → search "Google Sheets API" → **Enable**.

Only this one. The Drive API is unnecessary, because you create and share the
sheet yourself in step 4 rather than having the system do it.

## 3. Create the service account and its key

**APIs & Services → Credentials → Create Credentials → Service account**

- Name: `bitespeed-os-writer`
- Grant it no project roles — it needs none. Its access comes from the sheet
  being shared with it, nothing else.
- Create → open it → **Keys** tab → **Add Key → Create new key → JSON** →
  download.

Then move it somewhere sane and lock it down:

```bash
mkdir -p ~/.config/bitespeed && mv ~/Downloads/bitespeed-os-*.json ~/.config/bitespeed/sa.json && chmod 600 ~/.config/bitespeed/sa.json
```

Keeping it outside the project folder means it cannot be committed or zipped by
accident, whatever anyone does later.

**Copy the service account's email** — it looks like
`bitespeed-os-writer@<project>.iam.gserviceaccount.com`. You need it next.

## 4. Create the sheet and share it

[sheets.new](https://sheets.new) → name it **BiteSpeed Onboarding OS Tracker**.
Leave it empty; the system writes the headers and all 60 rows on first sync.

**Share → paste the service account email → Editor → Send.** Untick "notify
people" — a service account has no inbox.

Then take the ID out of the URL:

```
https://docs.google.com/spreadsheets/d/1AbC...XyZ/edit
                                      └──── this part ────┘
```

## 5. Put both in `.env`

```bash
GOOGLE_SA_JSON=/Users/<you>/.config/bitespeed/sa.json
SHEET_ID=1AbC...XyZ
SHEET_TAB=Account Tracker
```

`.env` is gitignored. The key itself is never read into source, never printed,
and never leaves the machine.

## 6. Python dependencies

```bash
.venv/bin/pip install -q google-api-python-client google-auth
```

---

## Verifying

Once `.env` has both values, I run a connectivity check that reads the sheet's
title and writes a single cell, then clears it. It confirms three things at
once: the key parses, the API is enabled, and the share actually landed.

The two failures worth recognising:

| Error | Cause |
|---|---|
| `403 ... has not been used in project ... or it is disabled` | step 2 skipped, or the key is from a different project |
| `404 Requested entity was not found` | sheet not shared with the service account, or wrong `SHEET_ID` |

A 403 that names *Drive* rather than *Sheets* means something tried to create
or list files — tell me, because that is a bug, not a setup problem.
