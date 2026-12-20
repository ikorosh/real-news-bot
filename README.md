# REAL NEWS — Persian News Bot

A free automated Persian news bot that runs on GitHub Actions.

It reads RSS feeds and public Telegram channels, uses Gemini to score and summarize
news in Persian, and posts important items to a Telegram channel.

---

## What you need

1. A Telegram bot token.
2. A Telegram channel where the bot is an administrator.
3. A Gemini API key.
4. A GitHub account.
5. Python 3.11+ and Git installed on Windows.

---

## Step 1 — Create the Telegram bot and channel

1. Open Telegram and search for **@BotFather**.
2. Send `/newbot`.
3. Choose a name and a username that ends with `bot`.
4. Copy the token. This is `TELEGRAM_BOT_TOKEN`.
5. Create a Telegram channel.
6. Open the channel settings → **Administrators** → **Add Admin**.
7. Add your bot and allow it to **Post messages**.
8. Note the channel username, for example `@my_news_channel`.
   This is `TELEGRAM_CHANNEL_ID`.

---

## Step 2 — Get a Gemini API key

1. Go to https://aistudio.google.com/apikey
2. Click **Create API key**.
3. Copy the key. This is `GEMINI_API_KEY`.

The default model in `config.yaml` is `gemini-3.1-flash-lite`, which has a free tier.
If Google deprecates it, change the `model` value in `config.yaml`.

---

## Step 3 — Create the GitHub repository

1. Go to https://github.com/new
2. Repository name: `real-news-bot`
3. Choose **Private** or **Public**.
4. Click **Create repository**.
5. Copy the repository URL.

---

## Step 4 — Clone the project on Windows

Open **PowerShell** and run these commands one by one.

```powershell
cd $HOME
git clone https://github.com/YOUR_USERNAME/real-news-bot.git
cd real-news-bot
```

Replace `YOUR_USERNAME` with your GitHub username.

### Create a Python virtual environment

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks the activation script, run this once and then try again:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Then activate again:

```powershell
.\.venv\Scripts\Activate.ps1
```

### Install dependencies

```powershell
python -m pip install --upgrade pip
pip install -r requirements.txt
```

---

## Step 5 — Run a local dry run

A dry run fetches and summarizes news but **does not send anything to Telegram**.
It also does **not** save `state.json`.

In PowerShell:

```powershell
$env:GEMINI_API_KEY="PASTE_YOUR_GEMINI_KEY"
$env:DRY_RUN="1"
python main.py
```

You should see log lines like `[INFO] Fetching sources...` and then
`[DRY RUN] Would send:` followed by formatted Persian posts.

If it works, you are ready to add the GitHub secrets.

---

## Step 6 — Add GitHub secrets

1. Open your repository on GitHub.
2. Click **Settings**.
3. In the left sidebar, click **Secrets and variables** → **Actions**.
4. Click **New repository secret**.
5. Add these three secrets exactly:

| Name | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | The token from BotFather |
| `TELEGRAM_CHANNEL_ID` | `@your_channel_username` |
| `GEMINI_API_KEY` | Your Gemini API key |

Do not add quotes around the values.

---

## Step 7 — Trigger the workflow manually

1. Open your repository on GitHub.
2. Click the **Actions** tab.
3. In the left sidebar, click **Real News Bot**.
4. Click **Run workflow**.
5. Leave the branch as `main` and click **Run workflow**.

The workflow will:

- install dependencies,
- run `python main.py`,
- post new items to Telegram,
- commit the updated `state.json` back to the repository.

The schedule also runs every 30 minutes automatically.

---

## How the workflow state works

The bot saves processed URLs and the last run time in `state.json`.
The GitHub Actions workflow commits this file back to the repository.

These commits also keep the scheduled workflow active. GitHub automatically
disables scheduled workflows in repositories with no activity for 60 days.
Committing `state.json` counts as activity and prevents that.

---

## How to change the Gemini model

Edit `config.yaml`:

```yaml
gemini:
  model: "gemini-3.1-flash-lite"
```

Replace the value with any current free-tier model from
https://aistudio.google.com/docs/models

---

## How to change sources and thresholds

All sources are in `config.yaml`.

- Add an RSS feed under `sources.rss`.
- Add a public Telegram channel under `sources.telegram`.
- Change `thresholds.min_importance` to control how strict posting is.
- Change `thresholds.min_importance_single_source` for Telegram-only items.
- Change `limits.max_posts_per_run` to cap posts per run.

---

## Main failure points and how to debug them

### 1. Missing secrets

The bot exits immediately with a message like:

```
Missing GEMINI_API_KEY
```

Fix: add the missing secret in GitHub or set the environment variable in PowerShell.

### 2. Telegram returns 403

The bot is not an administrator in the channel.

Fix: open the channel → Administrators → add the bot and allow posting.

### 3. Telegram returns 429

Telegram rate limit. The bot waits and retries automatically.
If it keeps happening, lower `limits.max_posts_per_run`.

### 4. Gemini returns 429 or quota errors

The bot caps calls per day with `gemini.max_calls_per_day`.
If the cap is reached, it skips analysis until the next UTC day.
You can lower the cap to stay well under the free-tier limit.

### 5. RSS feed returns nothing

The source may be down or the URL may have changed.
Check the log for `[WARN] RSS fetch failed for ...`.
Open the URL in a browser to confirm it still returns RSS.

### 6. Telegram web preview is disabled

Some channels disable `https://t.me/s/<username>`.
The bot logs a warning and continues with other sources.
Remove or replace that channel in `config.yaml`.

### 7. Gemini returns malformed JSON

The bot retries once. If it still fails, that batch is skipped and retried
on the next run.

### 8. GitHub Actions cannot commit `state.json`

Check that the workflow has:

```yaml
permissions:
  contents: write
```

Also check that the repository is not protected in a way that blocks the
`github-actions[bot]` user from pushing.

### 9. Windows blocks the virtual environment activation

Run:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Then activate the virtual environment again.

### 10. The model name is deprecated

Google may retire model names. If Gemini returns a model-not-found error,
change `gemini.model` in `config.yaml` to a current free-tier model.

---

## Quick checklist

- [ ] Telegram bot created and token copied
- [ ] Bot added as channel administrator
- [ ] Channel username noted
- [ ] Gemini API key created
- [ ] GitHub repository created
- [ ] Project cloned locally
- [ ] Dependencies installed
- [ ] Local dry run succeeded
- [ ] Three GitHub secrets added
- [ ] Workflow triggered manually
- [ ] Test post appears in the Telegram channel
