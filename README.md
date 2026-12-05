# Email System

A complete, self-contained email application built with **Python + Flask + SQLite**.
Registered users send and receive mail inside the system — with Inbox, Sent, Drafts,
Starred and Trash folders, CC/BCC, attachments, search, contacts and profiles.
No external mail server or API keys are needed.

## Features

- Register / login / logout with hashed passwords and secure sessions
- Profile: display name, signature, password change
- Folders: Inbox (unread counts), Sent, Drafts, Starred, Trash
- Compose with To / CC / BCC (BCC hidden from other recipients), attachments
  (max 5 files, 10 MB each, common document/image types), save drafts
- Reply, reply-all, forward (attachments carried over), star, mark read/unread
- Trash, restore, permanent delete, full-text search, pagination
- Contacts: add, edit, delete, search
- Responsive professional email-client layout

## Setup

Requires Python 3.10+ (developed on 3.12).

### Windows

```bat
cd email-system
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

### Linux / macOS

```bash
cd email-system
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Then open <http://127.0.0.1:5000> in your browser.

## First use

1. Click **Register** and create the first user (e.g. `alice`).
2. Log out and register a second user (e.g. `bob`) — mail is delivered between
   registered users of this system, addressed by username or email.
3. Log in as the first user, click **Compose**, write to the second user and send.
4. Log in as the second user — the mail is in the Inbox.

Optional demo users (demo only, created only when you run this explicitly):

```bash
python seed_demo.py   # creates alice/demo12345 and bob/demo12345
```

## Tests

```bash
pytest -q
```

Tests cover registration/login, send/receive with CC/BCC visibility, unknown
recipients, drafts, trash/restore, search, contacts, attachment round-trip and
password change.

## Configuration

| Environment variable | Purpose | Default |
|---|---|---|
| `EMAIL_SYSTEM_SECRET` | Session secret key | dev fallback (set in production) |
| `EMAIL_SYSTEM_DB` | SQLite database path | `email_system.db` |
| `EMAIL_SYSTEM_UPLOADS` | Attachment storage folder | `uploads/` |
| `PORT` | Port to listen on | `5000` |

## Project structure

```
email-system/
├── app.py              # Flask application (routes, mail logic, security)
├── seed_demo.py        # Optional explicit demo-user seeder
├── requirements.txt
├── SPECIFICATION.md    # Full specification and data model
├── templates/          # Jinja2 pages (mailbox, compose, contacts, …)
├── static/             # CSS + JavaScript
└── tests/              # pytest suite
```

See [SPECIFICATION.md](SPECIFICATION.md) for the full requirements and design.
