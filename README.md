AUREX - Persian technology and AI news bot for Telegram
=======================================================

WHAT THE BOT DOES
Every run it reads about 50 news sources, ignores anything older than 6 hours or already seen,
asks Google Gemini to score each item and write it in Persian, checks that uncertain news is
confirmed by another source, keeps good items in a queue, and posts AT MOST ONE of them to
@aurextec. Memory between runs is kept in state.json.


READ THIS FIRST: GITHUB FREE MINUTES
A PUBLIC repository runs Actions for free without a minute limit (standard runners).
A PRIVATE repository has about 2000 free minutes a month, and every run is rounded UP to a
whole minute. Every 30 minutes means about 1440 runs a month, so if runs take more than one
minute (likely), you will use about 2900 minutes and the bot stops before the month ends.
Choose one:
  a) Make the repository public. Your secrets stay hidden, but your code and state.json are visible.
  b) Stay private and run once an hour: in .github/workflows/news_bot.yml change
         - cron: "*/30 * * * *"
     to
         - cron: "0 * * * *"


SECRETS
  TELEGRAM_BOT_TOKEN     required   the token BotFather gave you
  TELEGRAM_CHANNEL_ID    required   @aurextec
  GEMINI_API_KEY         required   from https://aistudio.google.com/apikey
  ADMIN_CHAT_ID          optional   your numeric Telegram id, for private warnings
  CLOUDFLARE_API_TOKEN   optional   not used yet
Never write a secret into any file.

How to find ADMIN_CHAT_ID:
  1. In Telegram open your bot and press Start (the bot cannot message you before that).
  2. Send it any message.
  3. In your browser open the address below, with your token in place of TOKEN:
         https://api.telegram.org/botTOKEN/getUpdates
  4. Find "chat":{"id":123456789 ... The number is your ADMIN_CHAT_ID. Close the page.


TEST ON YOUR WINDOWS PC (recommended before GitHub)
  1. Install Python 3.11 from https://www.python.org/downloads/windows/
     Tick "Add python.exe to PATH" if the installer shows it.
  2. Unzip the project, for example to C:\aurex
  3. Open the folder in File Explorer, click the address bar, type powershell, press Enter.
  4. Type these lines one at a time:
         py -3.11 -m venv .venv
         .\.venv\Scripts\python.exe -m pip install -r requirements.txt
  5. Self-test (no internet and no keys needed once the packages are installed):
         .\.venv\Scripts\python.exe tools\selftest.py
     The last line should say ALL CHECKS PASSED.
     The self-test reads your config.yaml, so unusual settings can make some checks fail.
  6. Dry run: reads real news and calls Gemini, prints posts, sends nothing, saves nothing.
         $env:DRY_RUN="1"
         $env:GEMINI_API_KEY="paste-your-key-here"
         .\.venv\Scripts\python.exe main.py
     Your PC must be able to reach Google's Gemini service and the news sites.
     Persian text may look disconnected or reversed in PowerShell. That is only the console;
     Telegram shows it correctly.
  Closing the PowerShell window forgets the key.


PUT IT ON GITHUB
  1. Create a repository on github.com.
  2. The easiest way to upload is GitHub Desktop (https://desktop.github.com): clone your empty
     repository, copy ALL project files into that folder, including the folder .github,
     then Commit and Push. Do not copy the .venv folder.
  3. Check on github.com that .github/workflows/news_bot.yml exists.
  4. Repository Settings, Secrets and variables, Actions, New repository secret.
     Add each secret with exactly the names listed above.
  5. Repository Settings, Actions, General, Workflow permissions:
     choose "Read and write permissions" and Save.


RUN IT MANUALLY
  Open the Actions tab, choose "Real News Bot", press "Run workflow", then the green button.
  After that it also runs on its own schedule.
  Note: there is no dry run on GitHub. A manual run can really post to the channel.


READ THE LOG
  Actions tab, click a run, click the job "run", open "Run news bot". Times are UTC.
    Fetched 120 items, 51 of 53 sources OK    news read; failing sources are listed above it
    12 new candidates                         items not seen before
    Analyzed 12 items, 4 passed               what Gemini liked
    Queued 2 new items ... waiting 1          waiting = needs a second source
    Published: ...                            a post was sent
    Nothing to publish now                    normal: random gap, night time or daily limit


CHANGE THE GEMINI MODEL
  If the log says error 404 or "not found", open config.yaml and change
      model: "gemini-3.1-flash-lite"
  to a current model name from https://ai.google.dev/gemini-api/docs/models
  Choose a "Flash-Lite" or "Flash" model that has a free tier. Commit the change.


TURN POSTING ON OR OFF
  In config.yaml set posting.enabled to false. The bot still collects news but posts nothing,
  and queued items expire after 12 hours. Set true to resume.
  To stop completely: Actions tab, Real News Bot, the "..." button, Disable workflow.


ADD OR REMOVE A SOURCE
  Each source is one line under "sources:" in config.yaml. To remove one, delete its line
  (or put # in front). To add one, copy a similar line and change it. Keys:
    name                 unique name, also used to count independent sources
    url                  feed address, or https://t.me/s/channelname for a public channel
    tier                 official, media, persian, signal or world
    type: telegram       only for Telegram channels
    topic_hint           ai_tech, iran_internet or world_major (a hint for Gemini)
    max_items_per_run    newest items taken per run (default 6)
    keyword_filter       [word1, word2] keep only items containing one of them
    strip_publisher_suffix: true    remove " - Publisher" from titles
    use_feed_image: false           ignore pictures inside the feed
    allow_empty: true               an empty feed is not a failure (used for arXiv weekends)


ALL SETTINGS (config.yaml)
  gemini.model                        model name
  gemini.seconds_between_calls        pause between requests
  gemini.max_calls_per_day            our own daily limit (UTC day)
  gemini.batch_size                   news items in one request
  gemini.retry_429_wait_seconds       wait before retrying when Google says "too many requests"
  gemini.timeout_seconds              give up on one request after this
  limits.max_age_hours                ignore older news; also how long "waiting" items live
  limits.max_items_per_run            most items analyzed in one run
  limits.run_time_budget_seconds      no new Gemini batches after this
  limits.fetch_timeout_seconds        timeout per source
  limits.fetch_workers                sources read in parallel
  dedupe.similarity_threshold         how alike two titles must be to count as the same
  dedupe.recent_published_hours       how long published titles are remembered
  thresholds.per_topic                minimum score for each topic
  thresholds.breaking_threshold       score that may skip the gap, window and daily target
  posting.enabled                     true or false
  posting.target_per_day              normal posts per UTC day
  posting.max_per_day                 hard limit
  posting.topic_daily_caps            hard limit per topic
  posting.window_utc_start / end      posting hours in UTC (4 to 21 = 07:30 to 00:30 Tehran)
  posting.min_gap_minutes / max       the random pause between posts
  posting.queue_max_age_hours         older queued items are dropped
  publishing.signature                last lines of every post
  publishing.source_label             text before the link
  publishing.link_preview             preview for YouTube links
  publishing.company_hashtags         names that become a hashtag
  media.enabled                       send pictures
  media.min_importance_for_media      minimum score for a picture
  media.max_page_lookups_per_run      article pages opened to find pictures
  ai_images.enabled                   reserved, does nothing
  health.source_failure_runs          failed runs in a row before a warning
  health.no_post_hours                silent hours before a warning
  health.gemini_failures_alert        failed Gemini requests in a row before a warning
  health.max_alerts_per_day           most warnings per day
  state.processed_keep_days           how long handled links are remembered
  emoji_fallback                      emoji per category when Gemini gives none


KNOWN LIMITS
  - Telegram fetches photos by address, up to about 5 MB. If a photo is refused, text is sent.
  - GitHub schedules are often late by several minutes and can sometimes be skipped.
  - Feeds and the Telegram web preview can change or break without notice.
  - Gemini can make mistakes in facts or Persian. Read your channel regularly.
  - Reuters and AP links come through Google News and are long redirect links.
  - Feeds that give only a date (no time) may look older than 6 hours and be skipped.
    Items with no date at all are always skipped.
  - The posting window and daily counters use UTC.


TODO (later version)
  - Check Cloudflare Radar data to confirm Iran internet disruptions. Not implemented.
    Read Cloudflare's official documentation before adding it.
  - AI-generated images (ai_images.enabled). Not implemented.


TROUBLESHOOTING
  "Missing secrets"              a secret is absent or misspelled in GitHub
  Telegram HTTP 401              wrong bot token
  "chat not found" / "rights"    channel id is not @aurextec, or the bot is not an admin with
                                 permission to post
  Gemini error 400 or 403        wrong key, or the service is not available for your account
  Gemini error 404               wrong model name (see above)
  Gemini error 429               free quota used up; check limits in Google AI Studio and
                                 lower gemini.max_calls_per_day or run less often
  "config.yaml cannot be read"   a typing mistake; indentation must use spaces
  "Save state" step fails        set Workflow permissions to "Read and write"; a protected
                                 main branch also blocks it
  The same post appears twice    usually state.json was not saved; see the line above
  Nothing is ever posted         look for "Queued 0" (nothing good enough or unconfirmed),
                                 posting.enabled, and the posting hours
  Schedule stopped               GitHub may disable schedules in inactive repositories; open
                                 the Actions tab and enable the workflow again
  When you upload a new version  do not overwrite the state.json already on GitHub, or old
                                 news may be posted again
