# Newsroom monitor

Follow news feeds, see what each report adds to a story, and brief your editors with sources.

![A story with reports from three sources, what each one added, and figures on which they differ](docs/images/main.png)

## What it does

For editors of small newsrooms who follow many feeds. It puts reports about the same event into one story and shows what
each new report adds, so that nobody has to read the same news five times.

- Follows RSS and Atom feeds and reads them every 30 minutes. Saved feed files work too.
- Groups items into stories. You can split and merge them.
- Marks what is new in each item: a changed figure, a new stage such as "arrested", a new name.
- Shows where sources differ on a figure, with the time of each report.
- Counts independent texts, so one agency text on ten sites counts once.
- Moves stories up that are on your watch list, that you follow, or that have unseen developments.
- Searches all items by words and by meaning.
- Writes a briefing with a source for every line. An editor approves it before it counts as approved.

![A briefing that waits for an editor](docs/images/briefing.png)

## How it works

```
feeds, files ──► new items ──► stories ──► developments ──► score ──► list of stories
                 (or a new                 disagreements                 │
                  version)                                               ▼
                                             editor approves ◄── briefing with sources
```

1. Each feed is read in a separate process with limits on time and memory. A changed text becomes a new version of its
   item.
2. An item joins the story with the most similar words within 96 hours. Rare words and title words count more.
3. Fixed rules compare each item with everything earlier in its story.
4. The score is 2 for each independent text, 1 for each unseen development up to 5, 5 for the watch list and 3 for a
   followed story. The page shows the parts.

An archived story comes back when a new item adds a development to it.

## Where AI is used, and how it is checked

Grouping, developments, disagreements and the briefing itself use no AI. A small language model on your own server finds
items with a similar meaning; it sends nothing out.

If you tick the box, Claude adds one to three sentences to each story of a briefing. Code checks each sentence:

- It must cite items of the same story.
- Its numbers, capitalised names and quotations must be in the cited items.

Sentences that fail go back to the model once. What still fails is withheld and listed at the end of the briefing. You
can ask for another version with a note. Without AI, you get the same briefing without summaries. Only a signed-in
person can approve a briefing. API keys cannot.

## How good it is

On 35 invented items in 13 stories, all 42 pairs of items that belong together were found, with no wrong pair, and all
15 items that add something were flagged, with no false alarm:

```sh
uv run pytest -q tests/unit/test_newsroom_monitor.py -k labelled
```

The test fails below an F1 score of 0.95 for either. The items are short and synthetic, and were written by the
developer. Real news is harder. In a try with other invented items, follow-up reports that used other words, such as "a
worn rail was found" after "a tram derailed", started a story of their own. Use "Find the same event" for these.

The sentences of the live model have not been tried; the checks on them were tested with prepared answers.

## Try it with the API

Create a key on the account page.

```sh
curl "http://127.0.0.1:8000/api/v1/newsroom-monitor/stories?limit=2" -H "Authorization: Bearer $KEY"
```

```json
[{"id": "01a2a69a-b600-7670-9b7e-4da39c9def9f", "title": "Harbour bridge repairs delayed", "item_count": 2,
  "sources": ["Coast Dispatch", "Radio Lowland"], "score": 12,
  "why": ["2 independent texts", "3 unseen developments", "watch list: Oldhaven"], ...}, ...]
```

```sh
curl -X POST http://127.0.0.1:8000/api/v1/newsroom-monitor/briefings \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" -d '{"hours": 48, "max_stories": 2}'
```

```json
{"id": "01a2a6a3-79df-75af-8ea1-9cfabb22dcb4", "status": "working", "version": 1, "markdown": "", ...}
```

```sh
curl http://127.0.0.1:8000/api/v1/newsroom-monitor/briefings/01a2a6a3-79df-75af-8ea1-9cfabb22dcb4/markdown \
  -H "Authorization: Bearer $KEY"
```

```markdown
# Newsroom briefing

> NOT APPROVED. An editor has not approved this version.
...
## Tram derails in Tarnmouth

3 source(s), 2 independent text(s), 3 item(s).

What changed:

- Figure changed from 4 to 6: Six people were injured and 120 [5]
- New figure: 120 passengers walked to the next [5]

Check: reports differ on “people injured”. Tarnmouth Evening says 4 (22 Dec 08:10 UTC) [3]; ...
```

## Limits

- **English.** Names, figures, stages and grouping by words need English text. Items in other scripts appear, but each
  one stays a story of its own.
- Only what the feed contains is read, which is often a summary. Articles are not fetched. Pages that need a login or
  have no feed do not work.
- 50 feeds, 200 entries for each reading, 20 files at a time, 5 MB together, 50 watched terms, 200 items in a story.
- The plan limits items: 500, 5,000 or 20,000. When the desk is full, the oldest stories that nobody follows are
  removed. Followed stories stay.
- Figures are compared by the word after them. "14 injured" and "14 were taken to hospital" are not seen as the same
  count. An amount at the end of a sentence is shown as new, but is not compared.
- A difference between sources may only mean that one of them reported earlier. Look at the times.
- A briefing from the page covers the 8 stories with the highest score, up to 30 through the API. It says how many it
  left out. It uses the newest 40 items of a story.
- The checks on AI sentences find wrong numbers, names and quotations, not every wrong meaning. A single invented name
  that opens a sentence can pass. Read a briefing before you approve it.

## Data and privacy

- Titles, summaries, links and times of feed items are stored until they make room for newer ones or the organization is
  deleted. Items cannot be deleted one by one. If you stop a feed, its items stay.
- Uploaded files are deleted when they have been read. The last 200 search texts are kept.
- Everybody in your organization sees the same desk. "Seen" is for the whole team, not for one person. Briefings show
  the email address of who wrote and approved them.
- Anthropic receives the items of a briefing, only if you add summaries or ask for a new version.
- Feeds are fetched by your server, so their publishers see its address. Addresses in private networks are refused.
- Deleting a briefing removes its copy of the items.


## Run it on your computer

Needs [uv](https://docs.astral.sh/uv/) and Docker or Podman.

```sh
uv sync
deploy/dev.sh up                                                        # database, Redis, migrations
uv run uvicorn --factory entrypoints.api:create --port 8000 --reload    # http://127.0.0.1:8000
uv run platform-worker                                                  # in a second terminal
```

Sign up on the page. Without a mail server, the link to confirm your address is printed in the worker's log.
Everything except the AI features works without a key. To switch them on, set `ANTHROPIC_API_KEY` for the worker.

## Put it online

```sh
deploy/setup.sh                 # asks for domain, email and AI settings; creates passwords
deploy/deploy.sh --monitoring   # builds, backs up, migrates and starts everything with HTTPS
```

One server with 2 CPUs and 4 GB memory is enough to start. [docs/OPERATIONS.md](docs/OPERATIONS.md) covers the first
deployment, updates and undoing them, backups and restore, and what to do when something is wrong.

## What it comes with

| Part | What it does |
|---|---|
| Accounts | Sign-up, email confirmation, password reset, teams with roles, API keys, history |
| Separate customers | Every query names the customer, and Postgres row-level security enforces it again |
| AI spending limits | Per customer and for the whole service, reserved before each call |
| Background jobs | A queue in Postgres, saved together with the change that needs it |
| Monitoring | Grafana dashboard, Prometheus, and warnings by email: errors, speed, jobs, AI cost, database, disk, backups |
| Backups | Every day, checked when they are made, with a tested restore script |
| Build | GitHub checks lint, types and all tests against real Postgres and Redis, then publishes the image |

## Code

```
src/
  products/newsroom_monitor/
    domain/             rules and calculations, without any framework
    application/        use cases, and the interfaces they need
    infrastructure/     Postgres and other outside systems
    api/  web/          HTTP routes, pages
  foundation/           accounts, limits, jobs, AI access, in the same layers
  entrypoints/          API server, worker, operator's commands
migrations/  deploy/  tests/  docs/
```

- [API](docs/API.md): every route. A running service describes each field at `/docs`.
- [Architecture](docs/ARCHITECTURE.md): how the parts work together, and why.

```sh
uv run ruff check . && uv run mypy && uv run pytest -q -n 4    # needs deploy/dev.sh up
```

## Not included

- Payments. Plans exist and are enforced; an operator sets them with `platform-admin set-plan`.
- Terms of service and a privacy policy. You need both before you take customers. Customers' texts are sent to
  Anthropic for the AI features, so name it as a processor of their data.
- Two-factor sign-in, single sign-on, and running on more than one server without changes to `compose.yaml`.

This repository is generated from a larger one that shares the foundation between products.
