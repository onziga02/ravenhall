# RAVENHALL

Finds paid clipping campaigns, turns their rules into checklists, and scores which are worth doing. See [the plan](docs/RAVENHALL.md) and [the architecture](docs/ARCHITECTURE.md).

**Built so far: Layer 1, the campaign desk.** It doesn't make clips, join campaigns or post anything. Content Rewards is read automatically.

## Start it on Windows

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and open it.
2. Download this repository and unzip it.
3. Double-click `start.bat`. The first start creates your password, shows it, and takes a few minutes.
4. The dashboard opens at http://localhost:8000. Only your computer can open it.

To stop it, use **Stop everything** on the Health page, or quit Docker Desktop. Your data is kept.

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

`web` runs `ravenhall.dashboard.app`, and `worker` runs `ravenhall.worker`. Both need `DATABASE_URL`; the dashboard also needs `DASHBOARD_PASSWORD` and `SECRET_KEY`.
