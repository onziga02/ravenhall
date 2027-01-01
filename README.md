# RAVENHALL

Finds paid clipping campaigns, turns their rules into checklists, and scores which are worth doing. See [the plan](docs/RAVENHALL.md) and [the architecture](docs/ARCHITECTURE.md).

**Built so far**
- **Layer 1, the campaign desk:** finds campaigns on Content Rewards, reads their rules and scores them.
- **Layer 2, the clip finder:** turns a campaign's video into text, suggests the best moments, and lets you approve or reject them.

It doesn't edit finished clips, join campaigns or post anything yet.

## Start it on Windows

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and open it.
2. Download this repository and unzip it.
3. Double-click `start.bat`. The first start creates your password, shows it, and takes a few minutes.
4. The dashboard opens at http://localhost:8000. Only your computer can open it.

To stop it, use **Stop everything** on the Health page, or quit Docker Desktop. Your data is kept.

## Find moments in a video

1. Join a campaign on its own site, press **I have joined it**, and answer its open questions.
2. Download the campaign's footage. Put it in the `footage` folder, or upload it on the campaign's page.
3. Choose the video on the campaign's page, and say where the campaign gave it to you.
4. Review the suggestions under **Footage**.

The first video also downloads the speech model (about 500 MB). Speech is read on your own computer, and the video never leaves it. With a Claude API key, the text of the speech is sent to Claude to choose moments. Without one, a basic finder judges wording and rhythm only.

## Turn on AI reading

Without a Claude API key, RAVENHALL reads only hard facts (pay, platforms, length, budget) and asks you to confirm the rest. To turn on full reading, create a key in the [Claude Console](https://platform.claude.com/), put it after `ANTHROPIC_API_KEY=` in `.env`, and run `start.bat` again. It uses Claude Opus 5.6, which requires 30-day data retention. Daily spending stops at the limit on the Health page ($2 by default).

## How it behaves

- It reads public pages only, follows each site's robots.txt, and waits 4 seconds between requests. If a site refuses, that source switches off.
- It never reads Vyro, whose terms ban scraping. Paste its briefs instead.
- A rule counts as clear only if its words appear in the brief. Anything else becomes a question.
- Gambling campaigns are skipped unless you allow them.

## For developers

```
pip install -r requirements-dev.txt
DATABASE_URL=postgresql://…/ravenhall_test python -m pytest   # erases that database
```

`web` runs `ravenhall.dashboard.app`, `worker` runs `ravenhall.worker main`, and `media` runs `ravenhall.worker media` (video work, needs FFmpeg). Both need `DATABASE_URL`; the dashboard also needs `DASHBOARD_PASSWORD` and `SECRET_KEY`.
