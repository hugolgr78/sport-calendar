# Sport Calendar - phone version

A web page (that you can put on your phone's home screen like an app) plus a calendar link your phone's
own calendar app can subscribe to. A free GitHub job rebuilds the data about twice an hour, using the same
code as the desktop app. Nothing to keep switched on, and it costs nothing.

**What you get:** month calendar, day details, agenda, search, sport filters, timezone choice, "Results"
buttons (past and today only), a "next up" banner, and a `.ics` link that puts every event in your phone's
calendar with a reminder.

**What it can't do:** change your teams/players from the phone (you edit one file, see "Changing settings"),
or send push notifications. Reminders come from your phone's calendar app instead.

> **Privacy:** GitHub Pages is free only for *public* repositories, so the page and the data are reachable by
> anyone who has the link (nobody will find it by accident). It only contains sports schedules and the names
> of the teams/players you follow.

---

## One-time setup (about 10 minutes)

### 1. Make a GitHub repository
1. Sign in at github.com. Click **+** (top right) -> **New repository**.
2. Name it `sport-calendar`. Choose **Public**. Leave everything else alone. Click **Create repository**.

### 2. Upload the files
1. On the new empty repository page, click the link **uploading an existing file**.
2. Open this folder on your computer and **drag everything inside it** into the browser window
   (`build_site.py`, `core.py`, `providers.py`, `requirements.txt`, `phone_config.json`, `README.md`, the
   `site` folder and the `.github` folder).
3. Click **Commit changes**.

*If the `.github` folder didn't upload* (it's the one starting with a dot): click **Add file -> Create new file**,
type `.github/workflows/update.yml` as the name, paste in the contents of that file from this folder, and commit.

### 3. Put your own teams and players in
In the desktop app: **Settings -> General -> Export my settings for the phone version**. It saves
`phone_config.json` on your Desktop. In the repository, click `phone_config.json` -> the pencil icon, replace
its contents with the contents of your exported file, and **Commit changes**.

### 4. Turn on the website
Repository **Settings -> Pages -> Build and deployment -> Source: GitHub Actions**.

### 5. Run it for the first time
  Click the **Actions** tab -> **Update sport calendar** (left side) -> **Run workflow** -> **Run workflow**.
  After 2-3 minutes it should show a green tick. Your page is now at:

`https://YOUR-USERNAME.github.io/sport-calendar/`

(It then updates itself about every 30 minutes. If a run ever shows a red cross, open it and send me the
red lines.)

### 6. Put it on your phone
- **The app:** open the page on your phone. iPhone: Share -> **Add to Home Screen**. Android: the menu (⋮) ->
  **Install app** / **Add to Home screen**.
- **The calendar link:** in the page tap **⚙** -> **Subscribe (iPhone)**, or **Copy link**.
  - *iPhone:* tapping Subscribe opens Calendar and asks to subscribe. You can set how often it refreshes
    (Settings -> Calendar -> Accounts -> Subscribed Calendars).
  - *Android / Google Calendar:* on a computer open calendar.google.com -> **Other calendars +** ->
    **From URL** -> paste the link. Google refreshes these slowly (often every 12-24 hours) and may ignore the
    reminders inside the file, so set a default notification for that calendar.

---

## Changing settings later
Export again from the desktop app (step 3) and replace `phone_config.json` in the repository. Saving the file
rebuilds the page straight away.

## If something looks wrong
- **A sport shows older data** - the page's settings sheet (⚙) lists each source. If one failed on the last
  run (GitHub's servers can be blocked by a website), the previous data for it is kept and marked.
- **The page says it can't load data** - run the workflow once from the Actions tab.
- **Updates stopped after a long time** - GitHub pauses scheduled jobs in a repository with no activity for
  60 days. Press **Run workflow** (or commit any small change) to wake it up.
- **Updating the code** - when the desktop app's `core.py` / `providers.py` change, upload the new copies
  over the old ones in the repository.

## What's in the folder
| File | What it is |
|---|---|
| `site/index.html` | the phone page (also the installable app) |
| `build_site.py` | builds `events.json` + `calendar.ics` from the sports sources |
| `core.py`, `providers.py` | copies of the desktop app's data code |
| `phone_config.json` | which teams, players and sports to include |
| `.github/workflows/update.yml` | the job that runs twice an hour |
