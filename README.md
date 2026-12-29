<p align="center">
  <img src="assets/banner.svg" alt="Plexboxd: finish a movie on Plex, it lands in your Letterboxd diary" width="100%">
</p>

<p align="center">
  <img alt="No Letterboxd API needed" src="https://img.shields.io/badge/Letterboxd%20API-not%20required-3ecf8e?style=flat-square">
  <img alt="Official API optional" src="https://img.shields.io/badge/official%20API-optional-6aa9ff?style=flat-square">
  <img alt="Self-hosted with Docker" src="https://img.shields.io/badge/self--hosted-Docker-2496ed?style=flat-square&logo=docker&logoColor=white">
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-3776ab?style=flat-square&logo=python&logoColor=white">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-e5a00d?style=flat-square">
</p>

<p align="center">
  <b>Plexboxd</b> keeps your Letterboxd diary in sync with what you watch on Plex.<br>
  Finish a movie and it's logged on the right date, with your rating, your review, and the rewatch flag if you've seen it before.
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#faq">FAQ</a>
</p>

<p align="center">
  <img src="assets/dashboard.webp" width="100%" alt="The Plexboxd dashboard: recent movies with watch date, star rating, review and whether each one is logged to Letterboxd">
  <br><sub>The dashboard, shown with sample data</sub>
</p>

---

> [!IMPORTANT]
> **Plexboxd works without Letterboxd API access.** Letterboxd's API is granted case by case and most people never get a key, so by default Plexboxd runs in **web mode**: it signs in to letterboxd.com as you (your browser cookies, or your username and password) and uses the site's own diary form, the same one your browser submits. letterboxd.com is behind Cloudflare, so web mode comes with a **Cloudflare solver** ([FlareSolverr](https://github.com/FlareSolverr/FlareSolverr), started by the compose file; any compatible service works) that passes the challenge and hands Plexboxd the cookies to get through.
>
> If Letterboxd *has* given you API credentials, put them in `.env` and Plexboxd uses the official API instead. See [Letterboxd: web mode or API mode](#letterboxd-web-mode-or-api-mode).

> [!WARNING]
> **Web mode is unofficial.** It uses letterboxd.com's internal pages and forms, which Letterboxd can change or block at any time, and it goes around a protection Letterboxd put in front of its site. It acts only on your own account, from your own hardware, logging what you watched, but whether that's OK with [Letterboxd's terms](https://letterboxd.com/legal/terms-of-use/) is between you and Letterboxd. Use it for yourself, keep the request rate low (the defaults are a handful of requests per film), and don't be surprised if it needs a fix after a site update.

## Features

| | |
|---|---|
| 🎬 **Automatic diary entries** | Every movie you finish on Plex is logged with the date you watched it. |
| ⭐ **Ratings come with it** | Your Plex star rating carries over exactly. Both use half stars, so 4.5★ stays 4.5★. |
| ✍️ **Reviews too** | Write a review on Plex and the same text, with the spoiler flag, becomes your Letterboxd review. |
| 🔁 **Rewatch detection** | Seen it before? It's marked as a rewatch, based on your Plex history and your diary. |
| ⏳ **Time to think** | Waits a while after the credits (60 minutes by default) so you can rate and review on Plex first. |
| 📝 **Late reviews welcome** | Review it the next day? The entry is updated for up to a week afterwards. |
| 🧹 **No duplicates** | Already logged it by hand? It's skipped. |
| 🌊 **No flood on day one** | Only watches from the day you install are synced. Backfilling is opt-in. |
| 👀 **Preview mode** | Check each entry and press **Post** until you trust it, then switch to fully automatic. |
| 🖥️ **Web dashboard** | Sign-ins, recent activity, settings and diagnostics in one page. |
| 🏠 **Runs at home** | One Docker container on your NAS or server. Your data stays on your hardware. |

## How it works

```mermaid
flowchart LR
    A["🎬 You finish a movie<br/>on Plex"] --> B["Plexboxd sees it in your<br/>Plex server's watch history"]
    B --> C{"Wait for your<br/>rating & review"}
    C --> D["Match the film on Letterboxd<br/>by TMDB / IMDb ID"]
    D --> E{"Already in<br/>your diary?"}
    E -- yes --> F["Skip"]
    E -- no --> G["📔 Log diary entry<br/>(site's diary form, or the API)"]
    G -. "review added later" .-> H["Update the entry"]
```

1. **Watch.** Plexboxd checks your Plex server's watch history every few minutes and picks up movies played on your account. TV episodes are ignored, since Letterboxd is for films.
2. **Wait.** It gives you a grace period after the movie ends (60 minutes by default), so you can rate or review it on Plex first.
3. **Gather.** It reads your star rating from your Plex server and your written review from Plex's reviews service.
4. **Match.** It finds the film on Letterboxd by its TMDB ID (falling back to IMDb), so titles never need to match exactly. In web mode that's the `letterboxd.com/tmdb/<id>/` page; in API mode, the API's film lookup.
5. **Log.** If the film isn't already in your diary for that day (web mode reads your public RSS feed; API mode, your log entries), it creates a diary entry. If you review the film later, it updates that entry.

## Quick start

**You'll need:**
- A Plex Media Server you own. No Plex Pass is required.
- Docker and Docker Compose: a NAS (Synology, UGREEN, Unraid, TrueNAS…), a home server, or any always-on machine.
- A Letterboxd account. No API access needed (if you have it, see [API mode](#letterboxd-web-mode-or-api-mode)).

**1. Get the code**

```bash
git clone https://github.com/RamenNuudlss/PlexBoxd.git
cd PlexBoxd
```

**2. Create your `.env` file**

```bash
cp .env.example .env
```

Open `.env` and fill it in:

```ini
FLARESOLVERR_URL=http://127.0.0.1:8191      # your FlareSolverr/Byparr, or the bundled one
TZ=America/New_York                         # so diary dates match the day you watched
UI_PASSWORD=                                # optional: password-protect the dashboard
```

That's enough for web mode. The other variables in `.env.example` are optional (proxy, automatic re-sign-in, API mode); they're explained in [Configuration](#configuration).

**3. Start it**

```bash
docker compose up -d
```

This pulls the prebuilt image (amd64 and arm64). To build it from the source you cloned instead, add `--build`.

Already running FlareSolverr or Byparr for something else (Prowlarr, Jackett...)? Point `FLARESOLVERR_URL` at it and you're done. Otherwise let the compose file start one for you:

```bash
docker compose --profile solver up -d
```

That adds a `plexboxd-flaresolverr` container (a headless browser; first pull is a few hundred MB) on `127.0.0.1:8191`, which is what `.env.example` points at. Plexboxd runs on the host network, so it reaches it there.

**4. Open the dashboard** at your `PUBLIC_URL` and:

1. Click **Sign in with Plex**. You approve access on plex.tv, and Plexboxd never sees your Plex password.
2. Choose your Plex server.
3. **Connect Letterboxd.** Either paste your browser's letterboxd.com cookies (recommended: works with two-factor sign-in, and nothing but the cookies is ever sent anywhere), or enter your username and password, which Plexboxd sends once to letterboxd.com's own sign-in form and doesn't store. See [Signing in to Letterboxd](#signing-in-to-letterboxd-web-mode).
4. Watch a movie. 🍿

**Updating later**

```bash
git pull
docker compose pull
docker compose up -d
```

Your settings and sign-ins live in `./data` and are kept across updates.

> [!TIP]
> Preview mode is **on** by default, so new entries wait on the dashboard until you press **Post**. Once the matches look right, turn it off in **Settings** and everything logs automatically.

## The dashboard

Everything happens at `http://<your-server-ip>:8977`:

- **Status at a glance.** Whether Plex, Letterboxd and Plex reviews are connected, and whether entries post automatically or wait in preview mode.
- **Recent watches.** Every movie with its watch date, rating, review, rewatch and spoiler tags, and its status (Waiting, Ready, Logged, Skipped or Failed). Each row has **Post**, **Skip** and **Retry** buttons and a link to the film on Letterboxd.
- **Check now.** Look at Plex right away instead of waiting for the next check.
- **Settings.** Everything in the table below.
- **Diagnostics.** Live checks against Plex, Letterboxd and the Cloudflare solver with your sign-ins, for when something isn't syncing.

## Films you reviewed on Plex but didn't watch there

Plex lets you rate and review anything in its catalogue, not only what's in your library. Turn on **"Also log films I reviewed on Plex, even without a Plex watch"** in Settings and Plexboxd scans the reviews on your Plex profile (all of them, or from a date you choose) and logs each one to Letterboxd dated the day you wrote it, stars and text included. A film that's already in your Letterboxd diary gets the review added to that entry instead of a new one. A second toggle does the same for films you only star-rated. Entries from this scan are tagged "from Plex review" on the dashboard, and preview mode holds them like everything else, so turn it on first if you have a lot of old reviews.

## Letterboxd: web mode or API mode

| | Web mode (default) | API mode |
|---|---|---|
| Needs | A Letterboxd account, plus the Cloudflare solver | Your own API client ID and secret from Letterboxd |
| How it signs in | Your browser cookies, or username + password sent to letterboxd.com's sign-in form | Letterboxd's OAuth sign-in page |
| How it logs | The site's own log call (`/api/v0/production-log-entries`) | The official API |
| Duplicate / rewatch check | Your public RSS feed (last ~50 entries) | Your log entries via the API |
| Official? | No. Can break when the site changes | Yes |

Plexboxd picks the mode by itself (`LETTERBOXD_MODE=auto`): API mode if `LETTERBOXD_CLIENT_ID` and `LETTERBOXD_CLIENT_SECRET` are set, web mode otherwise. Force one with `LETTERBOXD_MODE=web` or `api`. Switching modes keeps your watch history; sign in to Letterboxd again afterwards.

### Signing in to Letterboxd (web mode)

**Option A: paste your cookies (recommended).** In your browser, signed in to letterboxd.com: open DevTools → Network, reload the page, click the first request to `letterboxd.com`, and copy the whole `Cookie` request header into the dashboard. A Netscape `cookies.txt` export works too. Treat the cookies like a password: anyone with them is signed in as you. Plexboxd keeps them in `./data` and sends them only to letterboxd.com.

**Option B: username and password.** Plexboxd sends them once to letterboxd.com's own sign-in form and keeps only the session cookies it gets back. The sign-in page is always behind a Cloudflare challenge, so this needs the solver. It doesn't work for accounts with two-factor sign-in; use cookies for those. To have Plexboxd sign in again by itself when a session expires, set `LETTERBOXD_USERNAME` and `LETTERBOXD_PASSWORD` in `.env`.

### The Cloudflare solver

letterboxd.com is behind Cloudflare, which challenges requests that don't come from a real browser. A solver is a separate service that opens the page in a headless browser, passes the challenge, and hands back the resulting cookies (`cf_clearance` and friends) and the browser's User-Agent. Plexboxd then makes its own requests with those, and asks the solver again when Cloudflare stops accepting them.

- The compose file can start **FlareSolverr** for you (`docker compose --profile solver up -d`), or point `FLARESOLVERR_URL` at one you already run. Any service that speaks the FlareSolverr API works: [Byparr](https://github.com/ThePhaseless/Byparr) is a drop-in replacement if FlareSolverr stops passing the challenge. Point `FLARESOLVERR_URL` at it.
- Cloudflare ties the clearance to the IP address it was issued for, so run the solver on the same machine or network as Plexboxd (the compose file does).
- `LETTERBOXD_VIA_SOLVER=challenge` (default) uses the solver only when challenged. If Cloudflare keeps challenging direct requests anyway, set `LETTERBOXD_VIA_SOLVER=all` to send every Letterboxd request through the solver's browser. Slower, but it's the real thing.
- If your server's IP is blocked outright, `LETTERBOXD_PROXY` sends Letterboxd requests through an HTTP or SOCKS proxy (for example a residential one). The solver then needs the same proxy (see its own docs).

Without a solver, pasted cookies often work for a while (your browser's `cf_clearance` cookie is in them) and then stop; the dashboard tells you when a request was blocked, and held watches are retried every 30 minutes.

## Configuration

### Settings (in the dashboard)

| Setting | Default | What it does |
|---|---|---|
| Preview mode | On | Hold entries until you press **Post** |
| Sync star ratings | On | Carry your Plex rating over |
| Sync written reviews | On | Carry your Plex review and spoiler flag over |
| Mark rewatches | On | Flag repeat viewings as rewatches |
| Wait after a watch | 60 min | Time to rate and review on Plex before logging |
| Check Plex every | 300 s | How often to read your watch history |
| Pick up late reviews for | 7 days | How long to keep updating an entry with a later review |
| Plex account ID | 1 | Whose watches to follow (1 is the server owner) |
| Only sync watches from | Install date | Move it earlier to backfill older watches |

### Environment variables

| Variable | Required | Description |
|---|---|---|
| `LETTERBOXD_MODE` | | `auto` (default), `web` or `api`. Auto means API mode if credentials are set, otherwise web mode. |
| `FLARESOLVERR_URL` | Web mode | A FlareSolverr-compatible solver, e.g. `http://192.168.1.50:8191` for one you already run, or `http://127.0.0.1:8191` for the bundled one |
| `LETTERBOXD_VIA_SOLVER` | | `challenge` (default): solver only when challenged. `all`: every Letterboxd request through the solver's browser |
| `LETTERBOXD_PROXY` | | Send Letterboxd requests through a proxy: `http://user:pass@host:port` or `socks5://...` |
| `LETTERBOXD_USERNAME` / `LETTERBOXD_PASSWORD` | | Web mode: sign in again automatically when the session expires (not for 2FA accounts) |
| `LETTERBOXD_CLIENT_ID` / `LETTERBOXD_CLIENT_SECRET` | API mode | Your own Letterboxd API credentials ([getting them](#getting-your-own-letterboxd-api-access)) |
| `PUBLIC_URL` | API mode | The address you open the dashboard at, e.g. `http://192.168.1.50:8977`. Letterboxd's OAuth sign-in returns to `PUBLIC_URL/letterboxd/callback`. |
| `TZ` | Recommended | Your time zone, e.g. `America/New_York`, so diary dates match the day you watched |
| `UI_PASSWORD` | | Password for the dashboard (any username works) |
| `PORT` | | Dashboard port (default `8977`) |
| `LOG_LEVEL` | | `info` (default) or `debug` |

## Getting your own Letterboxd API access

You don't need this for web mode. If you'd rather use the official API: access is granted case by case, and **every Plexboxd user needs their own**. There are no shared keys in this project, and there never will be: credentials are issued to the person Letterboxd approved.

**How to ask:**

1. Email **api@letterboxd.com**.
2. Briefly explain what you'll use it for. You can copy the template below and change the details.
3. Wait for Letterboxd to reply. Approval is at their discretion, and there's no set timeline.
4. When you get a client ID and secret, put them in `.env` as `LETTERBOXD_CLIENT_ID` and `LETTERBOXD_CLIENT_SECRET`, set `PUBLIC_URL`, and restart. Plexboxd switches to API mode; sign in with **Sign in with Letterboxd** on the dashboard.

When Letterboxd asks for a **redirect URL**, give the address of your Plexboxd dashboard followed by `/letterboxd/callback`, for example `http://192.168.1.50:8977/letterboxd/callback`. It must match `PUBLIC_URL` in your `.env`.

<details>
<summary><b>Email template</b></summary>

```text
Subject: API access request: personal Plex → Letterboxd diary sync (Plexboxd)

Hi Letterboxd team,

I'd like to request API access to run Plexboxd (https://github.com/RamenNuudlss/PlexBoxd),
an open-source, self-hosted tool, for my own account.

It logs films I finish on my Plex server to my Letterboxd diary with the watch date,
and carries over my Plex rating and review (with the spoiler flag) and the rewatch flag.

It acts only on my account, after I sign in with Letterboxd. It needs film lookup by
TMDB/IMDb ID, creating and editing my own log entries, and reading my own diary to avoid
duplicates. That's a handful of requests per film watched, with no scraping or bulk data use.

Thanks,
<your name>
Letterboxd: letterboxd.com/<your-username>
```
</details>

Plexboxd only uses what it needs:
- look up films by TMDB or IMDb ID;
- create and edit your own log entries;
- read your own diary, to avoid duplicates.

Keep your client secret private. It belongs in your `.env` file, which is already in `.gitignore`, and should never be committed to a repository, including your fork of this one.

## FAQ

<details>
<summary><b>Why isn't this just using the official API?</b></summary>
<br>
Because Letterboxd grants API access case by case, and most requests for a personal sync tool don't get a key. Plexboxd supports the API for people who have one; web mode exists so everyone else can use it. The API is the better option when you can get it: it's stable and it's what Letterboxd wants third-party tools to use.
</details>

<details>
<summary><b>Is web mode safe for my account?</b></summary>
<br>
Plexboxd does the same things you'd do by hand (open a film page, save a diary entry), a few requests per film, from your own hardware, and nothing is sent anywhere but letterboxd.com. Your cookies or session live in <code>./data</code> on your server; keep that folder private and set <code>UI_PASSWORD</code> if other people can reach the dashboard. It is still unofficial, and whether Letterboxd is fine with it is their call. Don't run it for other people's accounts.
</details>

<details>
<summary><b>Why does it need FlareSolverr? Can't it just send requests?</b></summary>
<br>
Cloudflare sits in front of letterboxd.com and challenges requests that don't look like a real browser, and the sign-in page is always challenged. The solver is a real (headless) browser that passes the challenge once; Plexboxd reuses the cookies it got until they expire. Any FlareSolverr-compatible service works, and a proxy can be added if your server's IP is blocked.
</details>

<details>
<summary><b>Can Plexboxd include an API key?</b></summary>
<br>
No. Letterboxd approves API access per applicant, and a client secret is meant to stay private. A key published in an open-source project would be exposed to everyone and would likely be revoked.
</details>

<details>
<summary><b>Do I need Plex Pass?</b></summary>
<br>
No. Plexboxd reads your server's own watch history, so it doesn't rely on Plex Pass webhooks.
</details>

<details>
<summary><b>What about TV shows?</b></summary>
<br>
Letterboxd is films only, so episodes are ignored. Movies in any library are synced.
</details>

<details>
<summary><b>Will it fill my diary with everything I've ever watched on Plex?</b></summary>
<br>
No. On first start it only syncs watches from that moment on. To backfill, set <b>Only sync watches from</b> to an earlier date. Preview mode is a good idea while you do.
</details>

<details>
<summary><b>How are rewatches detected?</b></summary>
<br>
A watch is a rewatch if any of these are true: Plex has an earlier play of the same movie on your account, your Letterboxd diary already has an earlier entry for it, or Plexboxd has logged it before.
</details>

<details>
<summary><b>I logged a movie by hand on Letterboxd. Will it be logged twice?</b></summary>
<br>
No. If your diary already has that film within a day of the Plex watch, Plexboxd skips it.
</details>

<details>
<summary><b>Where are Plex reviews read from?</b></summary>
<br>
Plex stores user reviews on its own servers, not on your Plex server. Plexboxd reads <i>your own</i> reviews through Plex's community API, which Plex hasn't publicly documented. That's the one unofficial interface Plexboxd uses, and it's on the Plex side, read-only, for your own data. If Plex changes it, reviews pause while watches and ratings keep syncing, and the dashboard tells you.
</details>

<details>
<summary><b>Where is my data stored?</b></summary>
<br>
In the <code>./data</code> folder next to your compose file: settings, sync history, the Plex token, and your Letterboxd sign-in (session cookies in web mode, API tokens in API mode). A password entered on the dashboard is not stored. Nothing is sent anywhere except Plex, Letterboxd and your own solver.
</details>

## Troubleshooting

| What you see | What to do |
|---|---|
| **"Sign in to Letterboxd again" / "session has expired"** | Your Letterboxd session or access expired. Sign in again from the dashboard (or set `LETTERBOXD_USERNAME`/`PASSWORD` for automatic re-sign-in). Pending watches are held, not lost. |
| **"Cloudflare challenge and no solver is configured"** | Set `FLARESOLVERR_URL` in `.env` to your FlareSolverr/Byparr, or start the bundled one with `docker compose --profile solver up -d` and use `http://127.0.0.1:8191`. |
| **"Cloudflare is still challenging requests after the solver ran"** | Make sure the solver runs on the same machine/IP as Plexboxd, try `LETTERBOXD_VIA_SOLVER=all`, try Byparr instead of FlareSolverr, or add `LETTERBOXD_PROXY`. **Diagnostics** shows what the solver gets back. |
| **"didn't answer with JSON" / "didn't hand out a CSRF token"** | letterboxd.com changed its pages or forms. Open an issue with the Diagnostics output. |
| **"Plex reviews couldn't be read"** | Plex changed its reviews service. Watches and ratings keep syncing. Run **Diagnostics** and check the issues for a fix. |
| **A movie shows "Skipped: no match"** | It has no TMDB/IMDb ID in Plex. Use **Fix Match** in Plex, then press **Retry**. |
| **Nothing shows up after watching** | Check the **Plex account ID** setting (1 is the server owner), then run **Diagnostics**. |
| **Diary dates are a day off** | Set `TZ` in your `.env` to your time zone, then `docker compose up -d`. |
| **Letterboxd sign-in says the redirect URL doesn't match** | `PUBLIC_URL` in `.env` must be exactly the address registered with Letterboxd (redirect `PUBLIC_URL/letterboxd/callback`). |
| **"Add your LETTERBOXD_CLIENT_ID…"** | You're in API mode without credentials. Add them, or set `LETTERBOXD_MODE=web`. |

## Roadmap

- [x] Plex sign-in, watch history, ratings and reviews
- [x] Rewatch detection, duplicate protection, preview mode, dashboard
- [x] Web mode: no Letterboxd API needed, with a pluggable Cloudflare solver
- [x] Reviews written on Plex are logged too, even for films you never played on Plex
- [x] Prebuilt Docker image on GitHub Container Registry
- [ ] Multiple Plex users, each with their own Letterboxd account
- [ ] Optional push notification when an entry is logged

## Contributing

Issues and pull requests are welcome. Run the tests with `pip install -r requirements.txt pytest && python -m pytest`. If the Plex review scan breaks, `sudo docker exec plexboxd python -m scripts.introspect_plex_community` prints what Plex's community API currently accepts. The web-mode client (`plexboxd/letterboxd_web.py`) depends on letterboxd.com's pages and forms, so fixes after a site change are the most useful kind of contribution; please include the Diagnostics output in issues.

## Disclaimer

Plexboxd is an independent project. It isn't affiliated with, endorsed by, or sponsored by Letterboxd or Plex. "Letterboxd" and "Plex" are trademarks of their respective owners.

## License

[MIT](LICENSE) © RamenNuudls
