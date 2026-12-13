# Inbox Relay

IMAP -> Gemini Flash (classify + extract) -> LangGraph -> **you approve in the local web dashboard** -> MCP tools / SMTP,
with a **pluggable calendar** (ICS files, CalDAV, Google; Microsoft stubbed) and conflict warnings.

```
poll IMAP ─► classify ─► extract ─► approve (interrupt) ─► execute
 (skip bulk)    │ nothing to do      │ one dashboard card     │ MCP: create_task,
                └─► END              │ per action:            │      add_calendar_event
                                     │ Approve · Skip · Edit  │ SMTP: send reply
                  calendar free/busy ┘ (conflict warning on event cards)
```

Nothing with side effects runs before you tap Approve. LangGraph's SQLite checkpointer means
pending approvals survive restarts.

If inbox processing fails (for example, because the mail or AI provider is temporarily
unavailable), the email is not marked complete. It retries automatically with exponential
backoff: 1, 2, 4, 8, 16, 32, then 60 minutes between attempts. Work interrupted by a crash
is recovered after a 15-minute processing lease expires.

---
## 1. Run locally
```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -U -e ".[caldav,google]"                   # drop extras you don't need
cp .env.example .env                                   # PowerShell: Copy-Item .env.example .env
python -m inbox_agent
```

On Windows PowerShell, activate the project's isolated environment with
`\.venv\Scripts\Activate.ps1` before installing or starting the app. Do not use the
machine-wide Python installation: other software can install incompatible Google SDK
versions. Confirm the environment is healthy with `python -m pip check`.
1. Add your Gemini API key (`GOOGLE_API_KEY`) and IMAP/SMTP account details to `.env`.
   For Gmail, enable 2FA and create an App Password.
2. Keep `DRY_RUN=true` at first (replies are shown, not sent).
3. Open **http://localhost:8000**. The dashboard checks for new mail automatically; use
   **Check inbox** to poll immediately. Review each suggested action and approve, skip, or edit
   reply drafts. Approved `.ics` events can be downloaded from Recent activity.

Outputs in `data/`: `tasks.md`, `calendar/*.ics`, `state.db`, `checkpoints.db`.

### Next.js dashboard (optional)

The built-in dashboard remains available at port 8000. A Next.js version lives in `web/` and
proxies browser API calls to that local FastAPI service, so the Python process continues to own
all credentials, polling, and approval execution.

```powershell
cd web
npm install
npm run dev
```

Open **http://localhost:3000** while the Python agent is running on port 8000. To point the
Next.js proxy at a different local backend, set `INBOX_RELAY_API_URL`, for example
`INBOX_RELAY_API_URL=http://127.0.0.1:8001 npm run dev`.

### Deploy the Next.js dashboard securely

Use `docker-compose.production.yml` on an always-on VM with a persistent disk. It runs the
Python agent and Next.js on a private Docker network; only Caddy is public. Caddy provides HTTPS
and requires a password before it forwards anything to the dashboard. Do **not** publish port
8000 or 3000 separately.

1. Point a domain's DNS A/AAAA record at the VM and allow inbound TCP ports 80 and 443.
2. Copy `.env.production.example` values into the VM's private `.env` alongside the normal agent
   settings. Generate a password hash with the command in that file and keep its single quotes.
   Keep `DRY_RUN=true` for the
   first deployment.
3. Create `data/` and give it to the container user: `mkdir -p data && sudo chown -R 1000:1000 data`.
4. Run `docker compose -f docker-compose.production.yml up -d --build`.
5. Visit `https://<your-domain>`, sign in with the dashboard password, send a test email, and
   approve only a dry-run action. Check `docker compose -f docker-compose.production.yml logs -f`.

The named `caddy_data` volume contains TLS certificates; back it up along with `data/`. The agent
is intentionally single-process because pending approvals use local SQLite state.

Set `SEND_ICS_COPY=true` to attach an importable `.ics` backup for every approved event,
including events successfully added to Google Calendar. Importing that attachment creates a
second copy, so use it only as a backup.

### Telegram approvals (optional)

Telegram can replace the local dashboard as the approval interface. Create a bot through
[@BotFather](https://t.me/BotFather), copy its token into `.env` as `TELEGRAM_BOT_TOKEN`, then
start a chat with the bot and send `/start`. It returns your numeric chat ID; put that in
`TELEGRAM_CHAT_ID`. Finally set `INBOX_INTERFACE=telegram` and start the agent normally.

Only that chat ID can approve actions or request an inbox check with `/check`. Telegram also
supports `/queue` for pending approvals and `/status` for the active mode and calendar backend.
Edited reply drafts always show a final preview and require one more explicit confirmation before
Inbox Relay uses them.

Telegram also supports exact-sender rules, stored locally in `data/state.db`:

```
/vip sender@example.com          # mark suggestions from a sender as high priority
/skip_sender sender@example.com  # discard future mail from a sender without an LLM call
/no_reply sender@example.com     # keep task/event suggestions, but never draft a reply
/rules                           # list sender rules
/unrule sender@example.com       # remove every rule for a sender
```

Every day at `DIGEST_HOUR` (18:00 in `TIMEZONE` by default), Telegram receives a summary of
automatic skips, completed actions, and approvals still waiting for review. Use `/digest` to send
the same 24-hour summary immediately, or set `DIGEST_HOUR=-1` to disable scheduled digests.

Attachment filenames are also labelled as likely invoices, resumes, meeting documents, or
action-required PDFs on approval cards. These are filename-only hints: Inbox Relay does not open,
upload, or treat attachment text as trusted instructions, and it never creates an action from a
filename alone.

Telegram approval cards with attachments include **View attachments**. It fetches the original
files only when you tap it and sends them only to the configured Telegram chat; files are not saved
by Inbox Relay. Forwarding is limited by `TELEGRAM_ATTACHMENT_MAX_BYTES` (20 MB by default) and
`TELEGRAM_ATTACHMENT_MAX_COUNT` (5 by default).

---
## 2. Choose a calendar backend (`CALENDAR_BACKEND` in `.env`)

| value | works with | setup |
|---|---|---|
| `ics` (default) | any calendar app | none. Download the generated `.ics` file from the dashboard and open it to import. No conflict checks. |
| `caldav` | iCloud, Fastmail, Nextcloud, Synology, **local Radicale** | URL + user + app password |
| `google` | Google Calendar | one-time OAuth (below) |
| `microsoft` | Outlook / M365 | **not implemented yet**; falls back to `.ics` |

Every real backend supports conflict warnings. If a backend call fails, the event is saved as an
`.ics` and the dashboard explains why, so an approved event is never lost. Only busy **times**
(never event titles) are sent to the LLM; event titles are shown only in your dashboard.

### CalDAV (iCloud / Fastmail / Nextcloud)
```
CALENDAR_BACKEND=caldav
CALDAV_URL=https://caldav.icloud.com/      # your provider's CalDAV URL
CALDAV_USER=...            CALDAV_PASSWORD=<app-specific password>
CALDAV_CALENDAR=Inbox Relay                # created if missing; avoid pointing at a Reminders list
```

### Google Calendar
1. Google Cloud console -> new project -> enable **Google Calendar API**.
2. OAuth consent screen: for personal use set the publishing status to **In production**
   (apps left in "Testing" have had refresh tokens that expire after about 7 days; you'll see an
   unverified-app warning, which is fine for your own account).
3. Credentials -> OAuth client ID -> **Desktop app** -> download JSON to `data/google_credentials.json`.
4. `python -m inbox_agent.google_auth` (needs a browser) -> writes `data/google_token.json`.
   Hosting remotely? Do this on your laptop and copy the token into the server's `data/`.
5. `CALENDAR_BACKEND=google`. Scope requested: `calendar.events` only.

### Local calendar on Windows or Ubuntu (Radicale)
Run a small local CalDAV server, then use the `caldav` backend. Works the same on both OSes.
```bash
mkdir -p radicale/data
# create the login (any user/password); needs Docker only for this one-liner
docker run --rm httpd:2.4-alpine htpasswd -nbB agent 'CHANGE_ME' > radicale/config/users
docker compose --profile radicale up -d --build radicale
```
`.env`: `CALENDAR_BACKEND=caldav`, `CALDAV_URL=http://localhost:5232/` (inside docker compose use
`http://radicale:5232/`), `CALDAV_USER=agent`, `CALDAV_PASSWORD=CHANGE_ME`.
If calendar discovery fails, set `CALDAV_URL=http://localhost:5232/agent/`.

Then subscribe your desktop calendar to it (add a CalDAV account pointing at
`http://localhost:5232/agent/`): Thunderbird, GNOME Calendar/Evolution (Ubuntu), KDE Kontact.
Radicale is bound to `127.0.0.1` only. Don't expose it beyond localhost without HTTPS.
Notes: the new Outlook for Windows has no automation hook; classic Outlook could get an
`outlook_com` backend (pywin32) if you need it.

---
## 3. Host it (Docker, always-on)
The app polls IMAP continuously and keeps SQLite state on disk, so it needs a host
that **doesn't sleep** and has a **persistent disk**. The dashboard port is published on host
localhost only; it is not exposed to the network.

- **Free options change often; verify before committing.** As of late 2026 reports: Oracle Cloud
  *Always Free* VMs are the main free always-on option (signup/capacity hurdles, idle instances can
  be reclaimed, allowances have been trimmed); Render/Koyeb free tiers sleep or lack workers; Fly.io
  and Railway aren't free for new accounts.
- Other good choices: a laptop/desktop/Raspberry Pi you leave on, or a ~$4-5/month VPS.
- Sleeping hosts break polling, and an ephemeral disk loses pending approvals and the
  processed-email list (old mail could be re-processed).

### Deploy on a VM (Oracle Always Free or any Ubuntu box)
```bash
# on the VM: SSH keys only, no inbound ports except SSH
curl -fsSL https://get.docker.com | sh && sudo usermod -aG docker $USER   # re-login
git clone <your repo> inbox-agent && cd inbox-agent    # or scp the zip
cp .env.example .env && nano .env                      # secrets live only here
mkdir -p data && sudo chown -R 1000:1000 data          # container user is uid 1000
docker compose up -d --build                           # add: --profile radicale  for local CalDAV
docker compose logs -f agent
```
- For remote hosting, access the dashboard through an SSH tunnel, for example
  `ssh -L 8000:127.0.0.1:8000 user@your-vm`, then open `http://localhost:8000`.
  A local `.ics` folder or a Radicale on your PC is not accessible to a remote host: use `caldav`
  (iCloud/Fastmail/Radicale-on-the-VM) or `google`.
- `docker ps` shows health; the container is "unhealthy" if IMAP polling keeps failing.
- Update: `git pull && docker compose up -d --build`. State survives in `./data`.

---
## Safety
- Email text is untrusted: prompts treat it as data, and the human approval gate is the real
  defence against prompt injection. Never add auto-approve for replies.
- The dashboard binds to localhost only. For remote access, use an SSH tunnel rather than
  exposing the web port publicly.
- Your mailbox credentials live on the host: SSH keys only, keep the OS patched, never commit `.env`.
- The free Gemini tier may use prompts for training: avoid it for sensitive mail.
- Newsletters/automated mail (List-Unsubscribe etc.) are skipped without an LLM call.

## Files
| file | role |
|---|---|
| `graph.py` | LangGraph: classify -> extract (+ busy context, conflict checks) -> approve -> execute |
| `web.py` / `static/index.html` | local dashboard, polling lifecycle, approval API and browser UI |
| `actions.py` | side effects: MCP tool calls + SMTP (post-approval only) |
| `mcp_server.py` / `tools_impl.py` | MCP tools: `create_task`, `add_calendar_event` (with ICS fallback), `list_busy` |
| `calendars/` | `ics`, `caldav`, `google`, `microsoft` (stub) backends behind one interface |
| `google_auth.py` | one-time Google OAuth helper |
| `Dockerfile`, `docker-compose.yml`, `radicale/` | hosting + optional local CalDAV server |

## Stretch ideas
- Implement the Microsoft Graph backend (MSAL device-code login, `/me/events`, `/me/calendarView`).
- Replace the local MCP server with real ones (Todoist, Notion) - tools are looked up by name.
- Langfuse/LangSmith tracing; a labelled-email eval set.
- Learn your tone from the Sent folder (few-shot examples in the extract prompt).
- Daily digest of skipped FYI mail; priority-sender allow-list.
