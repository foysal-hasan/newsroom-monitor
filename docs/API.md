# API of Newsroom monitor

Create a key on the account page and send it as `Authorization: Bearer <key>`. Errors have a `code` and a `message` that can be shown to people. A running service describes every field at `/docs`.

| Status | Meaning |
|---|---|
| 202 | Accepted; the result follows in the background |
| 401, 403 | Not signed in, or not allowed |
| 402 | A limit of the plan is reached |
| 404 | Not found, also for things of other customers |
| 409 | Somebody else changed it first |
| 422 | The input cannot be used; the message says why |
| 429 | Too many requests; `Retry-After` says how long to wait |

## Newsroom monitor

| Route | What it does |
|---|---|
| `GET /api/v1/newsroom-monitor/sources` | Feeds that are followed and sources that came from files. |
| `POST /api/v1/newsroom-monitor/sources` | The feed is read in the background now and then every 30 minutes. If it cannot be read, `last_error` says why. |
| `DELETE /api/v1/newsroom-monitor/sources/{source_id}` | Its items stay on the desk. |
| `POST /api/v1/newsroom-monitor/refresh` | Reads all feeds now, except those that were read in the last 5 minutes. |
| `POST /api/v1/newsroom-monitor/files` | Saved RSS or Atom files, up to 5 MB together. Read each file until its status is not `working`. |
| `POST /api/v1/newsroom-monitor/files/sample` | Two days of news from an invented town. |
| `GET /api/v1/newsroom-monitor/files/{file_id}` | Whether a file was read, and how many new items it had. |
| `GET /api/v1/newsroom-monitor/stories` | Highest score first. `why` lists the parts of the score. |
| `GET /api/v1/newsroom-monitor/stories/{story_id}` | A story with its items, what each one added, and the figures on which sources differ. |
| `GET /api/v1/newsroom-monitor/stories/{story_id}/related` | Other stories that may be about the same event. |
| `POST /api/v1/newsroom-monitor/stories/{story_id}/seen` | Marks everything in the version you read as seen, for the whole team. |
| `POST /api/v1/newsroom-monitor/stories/{story_id}/status` | Follows, archives or reopens a story. A new development also reopens an archived one. |
| `POST /api/v1/newsroom-monitor/stories/{story_id}/merge` | Moves all items into the other story and returns it. |
| `POST /api/v1/newsroom-monitor/stories/{story_id}/items/{item_id}/split` | Moves one item to a new story and returns that. |
| `GET /api/v1/newsroom-monitor/watch` | Terms that move a story up. |
| `POST /api/v1/newsroom-monitor/watch` | Adds a term and returns the whole list. Stories are marked in the background. |
| `DELETE /api/v1/newsroom-monitor/watch/{term_id}` | Stories that contain it lose the mark in the background. |
| `GET /api/v1/newsroom-monitor/search` | Finds items by their words, and by meaning once the search text has been read in the background. |
| `POST /api/v1/newsroom-monitor/briefings` | Written in the background. Read it until its status is not `working`; then it waits for a review. |
| `GET /api/v1/newsroom-monitor/briefings` | Newest first, without their text. |
| `GET /api/v1/newsroom-monitor/briefings/{briefing_id}` | One briefing as Markdown, with its status. |
| `DELETE /api/v1/newsroom-monitor/briefings/{briefing_id}` | Delete Briefing |
| `GET /api/v1/newsroom-monitor/briefings/{briefing_id}/markdown` | A version that is not approved says so at the top. |
| `POST /api/v1/newsroom-monitor/briefings/{briefing_id}/review` | Approves, rejects or revises the version you read. `revise` sends the items to Anthropic. Only a person can approve, so API keys get 403. |

## Sign in

| Route | What it does |
|---|---|
| `POST /api/v1/auth/register` | Create an account and an organization. Always answers the same, also when the address is known. |
| `POST /api/v1/auth/verify` | Confirm an email address with the token from the message. |
| `POST /api/v1/auth/login` | Sign in and get the session cookie. |
| `POST /api/v1/auth/logout` | End this session. |
| `POST /api/v1/auth/request-reset` | Send a link for a new password, if the account exists. |
| `POST /api/v1/auth/reset` | Choose a new password with the token from the message. Ends every session. |
| `POST /api/v1/auth/accept-invitation` | Join an organization with the token from the invitation. |

## Account

| Route | What it does |
|---|---|
| `GET /api/v1/account/me` | Who is signed in, and for which organization. |
| `GET /api/v1/account/members` | The people in your organization. |
| `POST /api/v1/account/invitations` | Invite somebody by email. Needs the admin role. |
| `DELETE /api/v1/account/members/{user_id}` | Remove somebody from your organization. Needs the admin role. |
| `GET /api/v1/account/api-keys` | Your organization's API keys, without the keys themselves. |
| `POST /api/v1/account/api-keys` | Create a key for your own programs. It is shown only once. |
| `DELETE /api/v1/account/api-keys/{key_id}` | Make a key useless at once. |
| `GET /api/v1/account/ai-usage` | AI cost of your organization this month, and its limit. |
| `GET /api/v1/account/history` | The latest 100 changes to members, keys and plan. |
| `GET /api/v1/products` | The products of this service. |
