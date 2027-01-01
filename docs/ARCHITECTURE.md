# RAVENHALL architecture

**Status:** approved on 1 January 2027. Layers 1 to 5 and the autopilot are built. The autopilot now joins, approves, posts and submits once your accounts are connected, which replaces the manual steps described below. For campaigns you have joined, a browser add-on reads the rules and footage links through your own sign-in, and the footage is downloaded automatically. It follows version 2 of [the plan](RAVENHALL.md), built around paid campaigns.

![System diagram](architecture-diagram.png)

## The design in one paragraph

RAVENHALL is one application on one server. Each part has a single job and hands its result to the next part through a shared database. A job queue runs the work, retries failures and keeps a record. You control it from a web dashboard that works on your phone. Anything that makes an agreement or posts in your name waits for you.

## Main design choices

| Choice | Decision | Why |
|---|---|---|
| Shape | One application with separate modules | Easier to build, run and fix than many small services. Heavy parts can move to their own machine later. |
| Language | Python | Strong tools for video, speech and AI |
| Database and queue | PostgreSQL for both | One system to run and back up, and no lost jobs after a restart |
| Dashboard | FastAPI web app, phone-friendly | You will post and submit from your phone |
| Video | FFmpeg | Reliable, free, and already suited to cutting, reframing and captions |
| Speech to text | Whisper on our own server | No fee per minute of footage |
| AI judgement | Google's free Gemini API, or the Claude API | Reads briefs and understands what a moment means. The free one has daily limits, and must pass a test on your own clips before it may approve any |
| Files | Server disk first, cloud storage later | Cheap to start, and only one module changes when we move |
| Packaging | Docker | The same setup runs on a test machine and the real server |

## The parts

| Part | Takes in | Gives out | Must never |
|---|---|---|---|
| **Scout** | Public campaign pages, or a brief you paste | A campaign record and a saved copy of the brief | Get around a login or a block |
| **Rule reader** | Saved brief | A checklist, with the exact sentence behind each rule | Guess an unclear rule |
| **Judge** | Checklist, rate, budget, past results | A score, the reasons, and take or skip | Hide why it skipped one |
| **Footage vault** | Footage the campaign supplies | Stored video tied to that campaign | Lend footage to another campaign without permission |
| **Transcriber** | Footage | Text with word timings | Re-do work already done |
| **Clip finder** | Transcript and checklist | Ranked moments with reasons | Pick a moment that changes the speaker's meaning |
| **Editor** | Chosen moment and account style | Finished vertical video, caption and ad label | Overwrite the original |
| **Checker** | Finished clip and checklist | Pass, fail or ask you, rule by rule | Pass a clip with an unanswered rule |
| **Publish desk** | Passed clips | A daily queue with a countdown for each submission | Queue a clip for a closed campaign |
| **Accountant** | Post links, view counts, payouts | Profit by campaign, clip and account | Count estimated money as paid money |
| **Learning** | Results | Updated scoring, with a note of what changed | Change a campaign rule or a safety rule |

## How one campaign moves

**Campaign:** found → rules read → scored → waiting for you → joined → active → closed

It can also be *skipped*, *needs an answer* or *paused*. If the budget runs out or the campaign pauses, its unfinished jobs stop automatically.

**Clip:** suggested → rendered → checked → ready → posted → submitted → approved → paid

It can also be *failed check*, *rejected* or *expired*. A rejected clip keeps its reason, so the Learning part can use it.

## How rules are enforced

This is the heart of the system. A brief becomes a list like this:

| Rule | Value | Checked by | Source |
|---|---|---|---|
| Platforms | TikTok, Instagram | Code | Sentence from the brief |
| Length | 20 to 60 seconds | Code | Sentence from the brief |
| Ad label | At the start of the video | Code, then AI | Campaign site terms |
| Banned topics | Politics | AI | Sentence from the brief |
| Tone | "Keep it positive" | AI, then you if unsure | Sentence from the brief |

- **Code checks facts** such as length, format, hashtags and deadlines.
- **AI checks meaning** such as tone and banned topics.
- **You decide** whatever neither can settle.
- If a brief changes, RAVENHALL saves the new version and rechecks every clip not yet posted.
- Text inside a brief is treated as information to read, never as commands for the machine.

## Posting and the submission deadline

1. The clip, caption and hashtags appear in your phone queue.
2. The campaign page is opened and ready **before** you post.
3. You post, then tap **Posted**. The countdown starts.
4. You paste the post link into RAVENHALL and submit it on the campaign site.
5. You tap **Submitted**, and tracking begins.

The countdown follows each campaign's rule. On Content Rewards it is 30 minutes.

The posting step is a replaceable connector. If an approved scheduling service fits later, we swap it in without changing the rest.

## What the database holds

| Record | Holds |
|---|---|
| **Sources** | Campaign sites and what each one allows us to read |
| **Campaigns** | Rate, budget, platforms, status, score |
| **Briefs and rules** | Every version of the brief and its checklist |
| **Accounts** | Your social accounts, topics and styles, without passwords |
| **Footage** | File, origin, and permission |
| **Moments and clips** | Timings, scores, versions, check results |
| **Posts** | Link, platform, times posted and submitted |
| **Money** | Estimated, approved and paid amounts, fees, costs |
| **Jobs and history** | Every action, error, retry and decision |

## The dashboard

- **Today:** what needs you now: join, answer, post, submit
- **Campaigns:** ranked list with scores and reasons
- **Production:** every clip and its stage
- **Money:** estimated, approved and paid, kept separate
- **Accounts:** performance of each social account
- **Health:** failed jobs, source problems, storage and AI spending
- **Stop switch:** pause one campaign, one account or everything

## When something goes wrong

| Problem | What happens |
|---|---|
| A site changes or blocks us | That source pauses and you are told. The rest continues. |
| A job fails | It retries with longer waits, then asks for help |
| The server restarts | Unfinished jobs resume, without making duplicates |
| A rule is unclear | The campaign waits for your answer |
| AI costs or the free daily allowance reach the limit | New AI work stops and existing clips continue |
| Storage fills up | New downloads stop, and footage from closed campaigns is offered for deletion |

## Security

- The dashboard requires a login and an encrypted connection.
- RAVENHALL never stores your social or campaign site passwords.
- API keys stay on the server, outside the code.
- The database is backed up daily, to a separate place.

## Growing it

Start with one server. Video rendering and transcription will slow down first, so they run as separate workers from day one. To make more clips, we add worker machines that take jobs from the same queue. Nothing else has to change.

## Code layout

```
ravenhall/
  core/         database, job queue, settings, history
  sources/      one connector for each campaign site
  rules/        rule reader and checker
  judge/        scoring and learning
  media/        footage, transcription, clip finder, editor
  publishing/   queue, deadlines, posting connectors
  money/        views, payouts, profit
  dashboard/    web pages
  tests/        sample briefs, sample videos, expected results
```

## What gets built in each layer

| Layer | Modules | Proof it works |
|---|---|---|
| **1. Campaign desk** | core, sources, rule reader, judge, first dashboard | Ranks real campaigns, and checklists match the briefs |
| **2. Clip finder** | footage vault, transcriber, clip finder | You approve most of its picks |
| **3. Editor and Checker** | editor, checker | Clips pass every rule, and broken test clips are caught |
| **4. Publish desk** | publishing | No missed deadlines |
| **5. Accountant** | money | Totals match your payouts |
| **6. Learning** | learning | Profit per clip rises |

## Still to settle

- **How each campaign site is read.** We check each site's terms before connecting it. Content Rewards' terms don't mention scraping, so its public pages are read automatically. Vyro's terms ban scraping, so its briefs are pasted in by hand.
- **Server size and monthly cost.** I'd measure these on real footage in Layer 2 instead of guessing now.
- **Automatic view counts.** These depend on what each platform's official connection allows. Manual entry is the fallback.
