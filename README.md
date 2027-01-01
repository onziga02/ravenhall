# RAVENHALL

Finds paid clipping campaigns, turns their rules into checklists, and scores which are worth doing. See [the plan](docs/RAVENHALL.md) and [the architecture](docs/ARCHITECTURE.md).

**Built so far**
- **Layer 1, the campaign desk:** finds campaigns on Content Rewards, reads their rules and scores them.
- **Layer 2, the clip finder:** turns a campaign's video into text, suggests the best moments, and lets you approve or reject them.
- **Layer 3, the editor and checker:** turns the strongest moments into vertical clips with captions and an ad label, writes the post caption, and tests each clip against the campaign's rules.
- **Layer 4, the publish desk:** plans when to post each approved clip, prepares the caption and steps for each platform, and counts down to the campaign's submission deadline.
- **Layer 5, the accountant:** tracks views, the campaign's decisions, payouts and costs, and shows your profit.

- **Autopilot:** joins good campaigns, approves clips, posts them to your accounts and submits the links, once you connect your accounts.

You set it up once. After that it needs you only for problems, new sign-ins and withdrawing your money.

## Start it on Windows

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and open it.
2. Download this repository and unzip it.
3. Double-click `start.bat`. The first start creates your password, shows it, and takes a few minutes.
4. The dashboard opens at http://localhost:8000. Only your computer can open it.

To stop it, use **Stop everything** on the Health page, or quit Docker Desktop. Your data is kept.

## Connect your browser (once)

RAVENHALL reads the campaigns you join through a small add-on in your own browser. The add-on only uses campaign pages on Content Rewards. It never sees your password, and it never posts or submits anything. It joins a campaign only when the autopilot is on.

1. Run `start.bat` once, so the add-on gets its key.
2. In Chrome, open `chrome://extensions`. In Edge, open `edge://extensions`.
3. Turn on **Developer mode**.
4. Click **Load unpacked** and choose the `extension` folder inside this folder.
5. Sign in to Content Rewards in that same browser.

After that, join a campaign on Content Rewards and leave the page open for a few seconds. RAVENHALL notices, reads the rules and any public Google Doc, downloads the footage from Dropbox or Google Drive, and suggests moments. It rechecks joined campaigns every hour while the browser is open.

YouTube links are not downloaded, because YouTube doesn't allow it. Ask the campaign for the file instead.

## Add a video yourself

1. Join a campaign on its own site, press **I have joined it**, and answer its open questions.
2. Put the campaign's footage in the `footage` folder, or upload it on the campaign's page.
3. Choose the video on the campaign's page, and say where the campaign gave it to you.
4. Review the suggestions under **Footage**.

The first video also downloads the speech model (about 500 MB). Speech is read on your own computer, and the video never leaves it. With an AI key, the text of the speech is sent to that AI to choose moments. Without one, a basic finder judges wording and rhythm only.

## Review finished clips

RAVENHALL makes clips from the three strongest moments of each video without asking. Change that number under **Health and settings**. Open **Clips** to watch one, change its hook, caption, picture or trims, and approve or reject it. You can download a clip once you approve it.

- A clip that breaks a rule, or has an unanswered rule, can't be approved.
- Required words, tags and #ad are added to every caption by code.
- With an AI key, the AI also checks written rules, using the spoken words and still pictures from the clip. Anything it isn't sure of is left for you. Without a key, you check those rules yourself.
- Switch on the platform's own paid-partnership label when you post.

## Post and submit

Approving a clip adds it to **Post**, once for each platform its campaign allows and you use. Posts are spaced out: at most 3 a day on each platform, 3 hours apart, between 10:00 and 22:00 in your time zone. Change this under **Health and settings**.

1. Open a post that is ready. Follow its steps: open the campaign, download the video, copy the caption, and post it.
2. Press **I posted it** straight away. The countdown starts.
3. Paste the post's link, submit it on the campaign, then press **I submitted it**.

The browser add-on shows a reminder when a clip is ready, and again at about 20 and 7 minutes before the deadline. Keep your browser open for these. Clips from a paused or closed campaign are held back. Press **Testing only** on a campaign to keep its clips out of the queue for good.

## Turn on the autopilot

Open **Autopilot** and finish its four steps: a free Google AI key, your Content Rewards sign-in (choose **Read and write**), a [Zernio](https://zernio.com/) key with your social accounts linked there (two are free), and the browser add-on. Then press **Start**. Before that, nothing is joined, posted or submitted for you. Starting means it accepts each campaign's terms in your name.

- **Joining** uses the Join button in your own browser, because Content Rewards has no official way to do it. Their terms don't mention automation either way, so this carries some risk for your account. It stops at anything it doesn't understand.
- **Approving** happens only when every rule was checked by code or AI and passed. Google's free AI first has to catch every mistake planted in a test on your own clips. Until it does, you approve clips yourself.
- **Posting** goes through Zernio with the paid partnership label switched on where the platform has one. A post is never sent twice, and never sent if its link couldn't be submitted.
- **Submitting, views, decisions and payouts** use Content Rewards' own service for creators.
- It stops itself if a post is flagged, or if 3 of the last 5 are rejected. **Stop** stops it at any time.

## Keep the books

With Content Rewards connected, steps 1 to 3 happen by themselves for its campaigns.

Open **Money** every few days.

1. Type in each post's views. TikTok, Instagram and Facebook views are always typed by hand.
2. On each post, choose **Approved** or **Rejected** when the campaign decides.
3. Record each payout when it arrives.
4. Enter the total the site says it has paid you. RAVENHALL shows any difference from your records.

Estimated, approved and paid money are kept apart, and profit counts only payouts you recorded. Estimates use the pay terms saved when you submitted the post, less the site's fee. Prize pools have no estimate, because the share isn't known until the pool ends.

To fill in YouTube views automatically, put a YouTube Data API key after `YOUTUBE_API_KEY=` in `.env` (add the line if it's missing) and run `start.bat` again. It checks every 6 hours.

## Turn on AI reading

Without an AI key, RAVENHALL reads only hard facts (pay, platforms, length, budget) and asks you to confirm the rest. Save a key on the **Autopilot** page to turn on full reading.

- **Google's free AI** is the normal choice. Make a key in [Google AI Studio](https://aistudio.google.com/apikey) and keep billing off. It uses `gemini-3.5-flash-lite` for reading, moments and captions, and `gemini-3.8-flash` for the check of each finished clip, with `gemini-3.6-flash` as its backup when that is overloaded. Each has to pass its own test. RAVENHALL stops at 500 and 20 requests a day, the free amounts seen in December 2026, and carries on the next day. Google can change these. On the free plan Google may use what it is sent (rules, speech and still pictures) to improve its products, and its staff may read it.
- **Claude** costs money for each use. It uses Claude Opus 5.6, which requires 30-day data retention. Daily spending stops at the limit on the Health page ($2 by default).

If both keys are in `.env`, Google's is used.

## How it behaves

- Its own scans read public pages only, follow each site's robots.txt, and wait 4 seconds between requests. If a site refuses, that source switches off. If Content Rewards refuses the add-on, it waits a day.
- It never reads Vyro, whose terms ban scraping. Paste its briefs instead.
- A rule counts as clear only if its words appear in the brief. Anything else becomes a question.
- Gambling campaigns are skipped unless you allow them.

## For developers

```
pip install -r requirements-dev.txt
DATABASE_URL=postgresql://…/ravenhall_test python -m pytest   # erases that database
```

`web` runs `ravenhall.dashboard.app`, `worker` runs `ravenhall.worker main`, and `media` runs `ravenhall.worker media` (video work, needs FFmpeg). Both need `DATABASE_URL`; the dashboard also needs `DASHBOARD_PASSWORD` and `SECRET_KEY`.
