# What you need to do

Three things, about 20 minutes. Everything else I do.

Keep a scratch note open — you're collecting **six values** that go into one
file at the end.

---

# Part 1 — Supabase (10 min)

### 1. Make the project

Go to [supabase.com/dashboard](https://supabase.com/dashboard) → **New project**.

- Name: `bitespeed-os`
- **Database password: make one up and write it down.** You cannot see it
  again, and you need it in step 3.
- Region: whichever is closest to you.
- Click Create. It takes 2–3 minutes to come up.

### 2. Copy the API values

Left sidebar → **Project Settings** → **API Keys**.

Copy these two:

| | Looks like |
|---|---|
| **Project URL** | `https://abcdefgh.supabase.co` |
| **Publishable key** | `sb_publishable_...` |

> ⚠️ There are two keys on that page. You want the **publishable** one. The
> secret one bypasses every permission rule in the system — if it goes in the
> browser, the role scoping is decoration.

### 3. Copy the database connection string

**Project Settings** → **Database** → **Connection string** → **URI** tab.

> ⚠️ Pick **Session pooler**, port **5432**. Not 6543 — that's the transaction
> pooler and it breaks prepared statements, which this uses heavily.

It looks like:

```
postgresql://postgres.abcdefgh:[YOUR-PASSWORD]@aws-0-ap-south-1.pooler.supabase.com:5432/postgres
```

Replace `[YOUR-PASSWORD]` with the password from step 1.

**That's Supabase done.** Three values: URL, publishable key, connection string.

---

# Part 2 — Google Sheets (10 min)

### 4. Make a Google Cloud project

[console.cloud.google.com](https://console.cloud.google.com) → project
dropdown at the top → **New Project** → name it `bitespeed-os` → Create.

Make sure it's selected in that dropdown before the next step.

### 5. Turn on the Sheets API

**APIs & Services** → **Library** → search `Google Sheets API` → **Enable**.

Only that one. Not Drive.

### 6. Make the service account

**APIs & Services** → **Credentials** → **Create Credentials** → **Service
account**.

- Name: `bitespeed-writer` → Create
- "Grant this service account access to project" → **Skip it.** Click Continue,
  then Done. It needs no project permissions at all.

### 7. Download its key

Click the service account you just made → **Keys** tab → **Add Key** →
**Create new key** → **JSON** → Create. A file downloads.

**Copy the service account's email while you're here** — it's at the top, and
looks like `bitespeed-writer@bitespeed-os.iam.gserviceaccount.com`.

Then move the key somewhere safe:

```bash
mkdir -p ~/.config/bitespeed && mv ~/Downloads/bitespeed-os-*.json ~/.config/bitespeed/sa.json && chmod 600 ~/.config/bitespeed/sa.json
```

### 8. Make the sheet and share it

Go to [sheets.new](https://sheets.new) → name it **BiteSpeed Onboarding OS**.
Leave it completely empty — the system writes the headers and all 60 rows.

Click **Share** → paste the service account email → set to **Editor** →
untick "Notify people" → **Share**.

> A service account has no inbox. If you leave notify ticked it just fails.

Then copy the sheet's ID out of the address bar:

```
https://docs.google.com/spreadsheets/d/1a2B3cD4eF5gH6iJ7kL8mN/edit
                                      └──── copy this ────┘
```

**That's Google done.** Two values: the key file path, the sheet ID.

---

# Part 3 — Gemini (1 min)

### 9. Reuse your existing key

It's already in the consuma project. Open that `.env`, copy the
`GEMINI_API_KEY=` line.

(Or make a fresh one at [aistudio.google.com/apikey](https://aistudio.google.com/apikey)
— free tier is fine.)

---

# Part 4 — Put it together

### 10. Create the file

```bash
cd ~/Desktop/bitespeed_os && cp .env.example .env && open -e .env
```

Fill in the six values you collected. Save it.

### 11. Tell me

Say "done" and I'll take it from there — install the dependencies, apply the
migrations, import the 60 accounts, seed the 11 logins, run the verification
against your workbook, and push everything to the sheet.

---

## If something goes wrong

| What you see | What it means |
|---|---|
| `password authentication failed` | the password in the connection string is wrong, or `[YOUR-PASSWORD]` is still literally in there |
| `could not translate host name` | the project is still starting — wait a minute |
| `prepared statement already exists` | you used port 6543. Switch to the session pooler, 5432 |
| `403 ... Sheets API has not been used` | step 5 was skipped, or the key is from a different Google Cloud project |
| `404 Requested entity was not found` | the sheet isn't shared with the service account, or the ID is wrong |

## One thing to know for later

Supabase free-tier projects **pause after about a week of inactivity** and then
every request fails with a 521. If you're demoing this, open the app the day
before — any query wakes it up and resets the clock.
