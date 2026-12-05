# Email System — Specification

## 1. Overview

A complete, self-contained email system. Users register accounts and exchange
mail inside the system. The application runs anywhere Python runs, with no
external mail server, API keys or frontend build step.

**Stack:** Python 3.12, Flask, SQLite, server-rendered HTML/CSS/JavaScript.

## 2. Functional requirements

### 2.1 Accounts
- Register with unique username (3–32 chars) and unique email; passwords ≥ 8
  characters, stored hashed (Werkzeug).
- Login by username or email; logout; server-side session.
- Profile: display name and signature (signature appended to new mail).
- Password change requires the current password.

### 2.2 Mail
- Folders: **Inbox, Sent, Drafts, Starred, Trash**, with unread/draft counts.
- Compose: To, CC, BCC (comma-separated usernames or emails), subject, body,
  attachments (≤ 5 files, ≤ 10 MB each, allow-listed extensions).
- Delivery is internal: every recipient must be a registered user; unknown
  recipients are rejected with a clear error and nothing is sent.
- BCC recipients receive the mail but are never shown to To/CC recipients;
  the BCC list is visible only to the sender.
- Save drafts (recipients may be incomplete), reopen and send them.
- Read/unread state, star/unstar, reply, reply-all (To+CC minus self, never
  BCC), forward (original attachments carried over).
- Delete moves mail to Trash (per user); restore; permanent delete.
- Search by subject, body, sender name; lists paginate at 20 per page.
- Attachments can be downloaded only by the sender or a recipient.

### 2.3 Contacts
- Per-user contacts: add, edit, delete, search by name/email/phone.

## 3. Non-functional requirements

- **Security:** parameterized SQL only; Jinja auto-escaping; CSRF token on all
  POST forms; HttpOnly SameSite session cookie; secret from
  `EMAIL_SYSTEM_SECRET` environment variable (dev fallback only); upload
  extension/size validation; no credentials in code.
- **Usability:** responsive email-client layout (sidebar, list, reading view);
  every control is functional; clear flash messages for errors/success.
- **Portability:** runs on Windows and Linux with `pip install -r
  requirements.txt` then `python app.py`; SQLite file database.
- **Testing:** pytest suite covering auth, CC/BCC visibility, drafts,
  trash/restore, search, contacts, attachments, password change.

## 4. Data model (SQLite)

| Table | Purpose |
|---|---|
| `users` | id, username (unique), email (unique), password_hash, display_name, signature, created_at |
| `emails` | id, sender_id, subject, body, status (`sent`/`draft`), draft_to/cc/bcc, created_at |
| `recipients` | email_id, user_id, kind (`to`/`cc`/`bcc`), is_read, is_starred, is_trashed, is_deleted |
| `sender_state` | email_id, is_starred, is_trashed, is_deleted (sender's view of sent/draft mail) |
| `attachments` | email_id, filename, stored_name, size, content_type |
| `contacts` | owner_id, name, email, phone, notes, created_at |

Per-user state lives on `recipients`/`sender_state`, so one user's trash or
star never affects another user's copy.

## 5. Routes

| Route | Method | Purpose |
|---|---|---|
| `/` | GET | Redirect to inbox or login |
| `/register`, `/login` | GET/POST | Account creation and sign-in |
| `/logout` | POST | Sign out |
| `/profile` | GET/POST | Display name, signature, password change |
| `/mail/<folder>` | GET | Folder list with search + pagination |
| `/mail/view/<id>` | GET | Read mail (marks read), attachment links |
| `/compose` | GET/POST | New mail, draft edit (`?draft=`), reply/forward (`?reply=&mode=`) |
| `/mail/<id>/action` | POST | star, toggle_read, trash, restore, delete |
| `/attachment/<id>` | GET | Download (sender/recipients only) |
| `/contacts` | GET/POST | Contact list/search and add/edit/delete |

## 6. Demo

No accounts are created automatically. Register two users manually, or run
`python seed_demo.py` explicitly to create demo-only users
`alice`/`bob` with password `demo12345`.
