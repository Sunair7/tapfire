# Put Tapfire online

This guide uses [Render](https://render.com) for the app and [Neon](https://neon.com) for the PostgreSQL database. Both have a free plan. `render.yaml` holds the Render settings, so there is little to fill in by hand.

Render also offers a free database, but [it expires 30 days after you create it](https://render.com/docs/free), which would take a portfolio link down with it.

## Before you start

- Accounts on GitHub, Render and Neon.
- All work committed. `.env` and the local database are git-ignored and stay on your computer.
- A public repository shows the name and email address stored in every commit. Check yours with `git log -1 --format="%an %ae"`.

## 1. Push the code to GitHub

With the [GitHub CLI](https://cli.github.com), from the project folder:

```powershell
gh auth login
```
```powershell
gh repo create tapfire --public --source . --remote origin
```
```powershell
git push -u origin main
```
```powershell
git push -u origin hosting
```

Use `--private` instead of `--public` to keep the code to yourself. Render can deploy private repositories too.

Each push starts the checks in `.github/workflows/ci.yml`: the test suite on SQLite and on PostgreSQL, then a 40-bot game on gunicorn. Wait for the green tick on the `hosting` branch. gunicorn does not run on Windows, so this is the first place the production server is tested.

## 2. Create the database

1. In Neon, create a project. Choose the region **AWS Europe (Frankfurt)**, the same city as `region` in `render.yaml`.
2. Click **Connect** and turn **Connection pooling** off. Tapfire keeps its own small pool of connections and was not tested with Neon's.
3. Copy the connection string. It starts with `postgresql://` and contains the password, so treat it as a secret.

For another region, change `region` in `render.yaml` before step 3. Render cannot change it later.

## 3. Create the app on Render

1. In the Render dashboard, choose **New > Blueprint** and connect the GitHub repository.
2. Select the `hosting` branch. (After you merge it, use `main`.)
3. Paste the Neon connection string as `DATABASE_URL`. Render generates `SECRET_KEY` itself.
4. Apply. The build installs the packages, creates the database tables and starts the app. The address looks like `https://tapfire-xxxx.onrender.com`.

## 4. Check the live site

**Visitor addresses.** Sign-up, login and join limits count per visitor address, so the app must know how many proxies stand in front of it.

1. Search the web for "what is my IP", then open `https://YOUR-APP.onrender.com/healthz`. Both must show the same address.
2. If `/healthz` shows a different one, raise `PROXY_COUNT` in `render.yaml` by one, commit, push, and look again after the deploy. Stop at the first number that shows your own address. A higher number would let visitors fake theirs.
3. Send a fake address. The answer must still be your own:

```powershell
curl.exe -H "X-Forwarded-For: 1.2.3.4" https://YOUR-APP.onrender.com/healthz
```

**A real game.**

1. Sign up, host a quiz, and scan the QR code with a phone on mobile data (not your Wi-Fi).
2. Play to the end and open the report under **History**.
3. Let 40 bots play the built-in quiz against the live site:

```powershell
python scripts/simulate_players.py --url https://YOUR-APP.onrender.com --bots 40
```

`WARN` lines mean a question arrived late, which is likelier over the internet. `FAIL` lines are real problems.

## 5. Add the demo content (optional)

The free plan has no shell, so run the script on your computer against the Neon database. `Read-Host` keeps the connection string out of your command history:

```powershell
$env:DATABASE_URL = Read-Host "Neon connection string"
```
```powershell
python scripts/seed_data.py
```
```powershell
Remove-Item Env:DATABASE_URL
```

The script prints the password of the demo accounts once. Do not skip the last command: until then, everything you run in that window uses the live database.

## Settings

| Variable | Needed | Meaning |
|---|---|---|
| `APP_ENV` | yes | `production`: HTTPS only, secure cookies, no debug output |
| `SECRET_KEY` | yes | Signs the session cookies. 32 or more random characters, or the app does not start. Changing it logs everyone out |
| `DATABASE_URL` | yes | PostgreSQL connection string. The app does not start in production without one |
| `PROXY_COUNT` | yes | Reverse proxies in front of the app (step 4) |
| `PORT` | set by the host | Port gunicorn listens on; 10000 if unset |
| `PUBLIC_URL` | no | Address in join links and QR codes. Only needed if it differs from the address the host opened |
| `MAX_PLAYERS` | no | Players per game, 60 if unset |
| `RATELIMIT_STORAGE_URI` | no | Leave unset while there is one process |

To change a value that is in `render.yaml`, edit the file and push. A value changed only in the dashboard is overwritten the next time the file changes.

## Good to know

- **One process, always.** Live games are in the server's memory. `gunicorn.conf.py` fixes one worker with 200 threads, and each connected phone or host screen uses one thread. More workers or instances need Redis first.
- **A deploy or restart ends running games.** Saved games and accounts are safe in the database. Do not push while people are playing.
- **The free app sleeps** after 15 minutes without traffic, and the next visitor waits about a minute. Open the site before a demo.
- **Updates:** every push to the connected branch deploys. If the build fails, the old version keeps running.

## Other hosts

Any host that runs one long-lived Python process and allows WebSockets works, such as Railway or Fly.io. Vercel does not. Use the same variables and these commands, then repeat step 4:

```
pip install -r requirements.txt && flask --app run db upgrade
gunicorn run:app
```

Only the Render settings are included here, and no other host has been tried.
