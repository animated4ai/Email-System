"""Email System — a complete, self-contained internal email application.

Stack: Python 3.12 + Flask + SQLite + HTML/CSS/JavaScript.
Run:  pip install -r requirements.txt && python app.py
"""

import os
import re
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.environ.get("EMAIL_SYSTEM_DB", os.path.join(BASE_DIR, "email_system.db"))
UPLOAD_DIR = os.environ.get("EMAIL_SYSTEM_UPLOADS", os.path.join(BASE_DIR, "uploads"))

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024  # 10 MB per file
MAX_ATTACHMENTS_PER_MAIL = 5
ALLOWED_EXTENSIONS = {
    "txt", "pdf", "png", "jpg", "jpeg", "gif", "webp",
    "doc", "docx", "xls", "xlsx", "ppt", "pptx",
    "csv", "zip", "md", "mp3", "mp4",
}
EMAIL_DOMAIN = "codebrothers.pvf.cc"; PAGE_SIZE = 20

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("EMAIL_SYSTEM_SECRET", "dev-only-change-me")
app.config["MAX_CONTENT_LENGTH"] = 55 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")


# --------------------------------------------------------------------------
# Database helpers
# --------------------------------------------------------------------------

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    db = sqlite3.connect(DATABASE); _cols = {r[1] for r in db.execute("PRAGMA table_info(users)")}; [db.execute(f"ALTER TABLE users ADD COLUMN {c} TEXT NOT NULL DEFAULT ''") for c in ("first_name", "last_name") if _cols and c not in _cols]
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            display_name TEXT NOT NULL DEFAULT '', first_name TEXT NOT NULL DEFAULT '', last_name TEXT NOT NULL DEFAULT '',
            signature TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS emails (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_id INTEGER NOT NULL REFERENCES users(id),
            subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'sent' CHECK (status IN ('sent','draft')),
            draft_to TEXT NOT NULL DEFAULT '',
            draft_cc TEXT NOT NULL DEFAULT '',
            draft_bcc TEXT NOT NULL DEFAULT '', scheduled_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS recipients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email_id INTEGER NOT NULL REFERENCES emails(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id),
            kind TEXT NOT NULL CHECK (kind IN ('to','cc','bcc')),
            is_read INTEGER NOT NULL DEFAULT 0,
            is_starred INTEGER NOT NULL DEFAULT 0,
            is_trashed INTEGER NOT NULL DEFAULT 0,
            is_deleted INTEGER NOT NULL DEFAULT 0, label TEXT NOT NULL DEFAULT '', snoozed_until TEXT,
            UNIQUE (email_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS sender_state (
            email_id INTEGER PRIMARY KEY REFERENCES emails(id) ON DELETE CASCADE,
            is_starred INTEGER NOT NULL DEFAULT 0,
            is_trashed INTEGER NOT NULL DEFAULT 0,
            is_deleted INTEGER NOT NULL DEFAULT 0, label TEXT NOT NULL DEFAULT '', snoozed_until TEXT
        );
        CREATE TABLE IF NOT EXISTS attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email_id INTEGER NOT NULL REFERENCES emails(id) ON DELETE CASCADE,
            filename TEXT NOT NULL,
            stored_name TEXT NOT NULL,
            size INTEGER NOT NULL,
            content_type TEXT NOT NULL DEFAULT 'application/octet-stream'
        );
        CREATE TABLE IF NOT EXISTS contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL REFERENCES users(id),
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            phone TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """
    )
    db.commit()
    db.close()


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------
# Auth / CSRF helpers
# --------------------------------------------------------------------------

def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    return get_db().execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


@app.context_processor
def inject_globals():
    user = current_user() if session.get("user_id") else None
    counts = {"inbox": 0, "drafts": 0, "scheduled": 0, "snoozed": 0}
    if user:
        db = get_db()
        counts["inbox"] = db.execute(
            "SELECT COUNT(*) c FROM recipients r JOIN emails e ON e.id=r.email_id WHERE r.user_id=? AND e.status='sent' AND r.is_read=0 AND r.is_trashed=0 AND r.is_deleted=0 AND (r.snoozed_until IS NULL OR r.snoozed_until<=datetime('now'))",
            (user["id"],),
        ).fetchone()["c"]
        counts["drafts"] = db.execute(
            "SELECT COUNT(*) c FROM emails e JOIN sender_state s ON s.email_id=e.id "
            "WHERE e.sender_id=? AND e.status='draft' AND e.scheduled_at IS NULL AND s.is_trashed=0 AND s.is_deleted=0",
            (user["id"],),
        ).fetchone()["c"]
    counts["scheduled"] = db.execute("SELECT COUNT(*) c FROM emails WHERE sender_id=? AND status='draft' AND scheduled_at IS NOT NULL", (user["id"],)).fetchone()["c"] if user else 0; counts["snoozed"] = db.execute("SELECT COUNT(*) c FROM recipients WHERE user_id=? AND snoozed_until>datetime('now') AND is_trashed=0 AND is_deleted=0", (user["id"],)).fetchone()["c"] if user else 0; return {"csrf_token": csrf_token, "current_user": user, "counts": counts, "email_domain": EMAIL_DOMAIN, "labels": LABELS, "label_colors": dict(LABELS)}


@app.before_request
def check_csrf():
    if request.method == "POST":
        token = request.form.get("csrf_token", "")
        if not token or token != session.get("csrf"):
            abort(400, "Invalid CSRF token. Please go back and try again.")


# --------------------------------------------------------------------------
# Mail helpers
# --------------------------------------------------------------------------

def parse_addresses(raw):
    return [a.strip() for a in (raw or "").replace(";", ",").split(",") if a.strip()]


def resolve_recipients(db, addresses):
    """Return (users, missing). Addresses may be usernames or emails."""
    users, missing, seen = [], [], set()
    for addr in addresses:
        row = db.execute(
            "SELECT * FROM users WHERE username = ? COLLATE NOCASE OR email = ? COLLATE NOCASE",
            (addr, addr),
        ).fetchone()
        if row is None:
            missing.append(addr)
        elif row["id"] not in seen:
            seen.add(row["id"])
            users.append(row)
    return users, missing


def save_attachments(db, email_id, files):
    saved = 0
    for f in files:
        if not f or not f.filename:
            continue
        if saved >= MAX_ATTACHMENTS_PER_MAIL:
            raise ValueError(f"Maximum {MAX_ATTACHMENTS_PER_MAIL} attachments per email.")
        ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
        if ext not in ALLOWED_EXTENSIONS:
            raise ValueError(f"File type .{ext or '?'} is not allowed: {f.filename}")
        data = f.read()
        if len(data) > MAX_ATTACHMENT_BYTES:
            raise ValueError(f"Attachment too large (max 10 MB): {f.filename}")
        stored = f"{uuid.uuid4().hex}_{secure_filename(f.filename)}"
        with open(os.path.join(UPLOAD_DIR, stored), "wb") as fh:
            fh.write(data)
        db.execute(
            "INSERT INTO attachments (email_id, filename, stored_name, size, content_type) VALUES (?,?,?,?,?)",
            (email_id, f.filename, stored, len(data), f.content_type or "application/octet-stream"),
        )
        saved += 1
    return saved


def mail_access(db, email_id, user_id):
    """Return (email, recipient_row or None, sender_state or None) if user may see it."""
    email = db.execute("SELECT * FROM emails WHERE id=?", (email_id,)).fetchone()
    if email is None:
        return None, None, None
    rec = db.execute(
        "SELECT * FROM recipients WHERE email_id=? AND user_id=?", (email_id, user_id)
    ).fetchone()
    state = db.execute("SELECT * FROM sender_state WHERE email_id=?", (email_id,)).fetchone()
    if rec is None and email["sender_id"] != user_id:
        return None, None, None
    return email, rec, state


def folder_query(folder, user_id, q=""):
    """Return (sql, params) listing emails for a folder, newest first."""
    like = f"%{q}%"
    search = ""
    search = (" AND (e.subject LIKE ? OR e.body LIKE ? OR u.username LIKE ? OR u.display_name LIKE ?)") if q else ""; _fq = feature_folder_query(folder, user_id, search, like, q) if folder in ("scheduled", "snoozed", "all") or folder.startswith("label-") else None; params = [user_id]
    if _fq: return _fq
    search = search
    if folder == "inbox":
        sql = ("SELECT e.*, u.username AS sender_name, u.display_name AS sender_display, "
               "r.is_read, r.is_starred, r.kind, r.label AS label, r.snoozed_until AS snoozed_until FROM emails e "
               "JOIN recipients r ON r.email_id=e.id JOIN users u ON u.id=e.sender_id "
               "WHERE r.user_id=? AND r.is_trashed=0 AND r.is_deleted=0 AND e.status='sent' AND (r.snoozed_until IS NULL OR r.snoozed_until<=datetime('now'))" + search)
    elif folder == "sent":
        sql = ("SELECT e.*, u.username AS sender_name, u.display_name AS sender_display, "
               "1 AS is_read, s.is_starred, 'to' AS kind FROM emails e "
               "JOIN sender_state s ON s.email_id=e.id JOIN users u ON u.id=e.sender_id "
               "WHERE e.sender_id=? AND e.status='sent' AND s.is_trashed=0 AND s.is_deleted=0" + search)
    elif folder == "drafts":
        sql = ("SELECT e.*, u.username AS sender_name, u.display_name AS sender_display, "
               "1 AS is_read, s.is_starred, 'to' AS kind FROM emails e "
               "JOIN sender_state s ON s.email_id=e.id JOIN users u ON u.id=e.sender_id "
               "WHERE e.sender_id=? AND e.status='draft' AND e.scheduled_at IS NULL AND s.is_trashed=0 AND s.is_deleted=0" + search)
    elif folder == "starred":
        sql = ("SELECT e.*, u.username AS sender_name, u.display_name AS sender_display, "
               "r.is_read, 1 AS is_starred, r.kind FROM emails e "
               "JOIN recipients r ON r.email_id=e.id JOIN users u ON u.id=e.sender_id "
               "WHERE r.user_id=? AND r.is_starred=1 AND r.is_trashed=0 AND r.is_deleted=0 AND e.status='sent'" + search +
               " UNION ALL "
               "SELECT e.*, u.username, u.display_name, 1, 1, 'to' FROM emails e "
               "JOIN sender_state s ON s.email_id=e.id JOIN users u ON u.id=e.sender_id "
               "WHERE e.sender_id=? AND e.status='sent' AND s.is_starred=1 AND s.is_trashed=0 AND s.is_deleted=0" + search)
        search = (" AND (e.subject LIKE ? OR e.body LIKE ? OR u.username LIKE ? OR u.display_name LIKE ?)") if q else ""; _fq = feature_folder_query(folder, user_id, search, like, q) if folder in ("scheduled", "snoozed", "all") or folder.startswith("label-") else None; params = [user_id] + ([like] * 4 if q else []) + [user_id] + ([like] * 4 if q else [])
        return sql + " ORDER BY created_at DESC, id DESC", params
    elif folder == "trash":
        sql = ("SELECT e.*, u.username AS sender_name, u.display_name AS sender_display, "
               "r.is_read, r.is_starred, r.kind, r.label AS label, r.snoozed_until AS snoozed_until FROM emails e "
               "JOIN recipients r ON r.email_id=e.id JOIN users u ON u.id=e.sender_id "
               "WHERE r.user_id=? AND r.is_trashed=1 AND r.is_deleted=0" + search +
               " UNION ALL "
               "SELECT e.*, u.username, u.display_name, 1, s.is_starred, 'to', s.label, s.snoozed_until FROM emails e "
               "JOIN sender_state s ON s.email_id=e.id JOIN users u ON u.id=e.sender_id "
               "WHERE e.sender_id=? AND s.is_trashed=1 AND s.is_deleted=0" + search)
        search = (" AND (e.subject LIKE ? OR e.body LIKE ? OR u.username LIKE ? OR u.display_name LIKE ?)") if q else ""; _fq = feature_folder_query(folder, user_id, search, like, q) if folder in ("scheduled", "snoozed", "all") or folder.startswith("label-") else None; params = [user_id] + ([like] * 4 if q else []) + [user_id] + ([like] * 4 if q else [])
        return sql + " ORDER BY created_at DESC, id DESC", params
    else:
        abort(404)
    if q:
        params += [like] * 4
    return sql + " ORDER BY e.created_at DESC, e.id DESC", params


def recipient_names(db, email_id, kinds, hide_bcc_from=None):
    rows = db.execute(
        "SELECT r.kind, u.username, u.display_name, u.email FROM recipients r "
        "JOIN users u ON u.id=r.user_id WHERE r.email_id=? ORDER BY r.id",
        (email_id,),
    ).fetchall()
    out = []
    for r in rows:
        if r["kind"] not in kinds:
            continue
        if r["kind"] == "bcc" and hide_bcc_from is not None:
            continue
        out.append(r["display_name"] or r["username"])
    return out


# --------------------------------------------------------------------------
# Auth routes
# --------------------------------------------------------------------------

@app.route("/")
def index():
    return redirect(url_for("mailbox", folder="inbox") if session.get("user_id") else url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip().removesuffix("@" + EMAIL_DOMAIN)
        first_name = request.form.get("first_name", "").strip()
        last_name = request.form.get("last_name", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", ""); display = " ".join(p for p in (first_name, last_name) if p) or request.form.get("display_name", "").strip(); email = f"{username}@{EMAIL_DOMAIN}"
        if not USERNAME_RE.match(username):
            flash("Username must be 3-32 characters: letters, numbers, . _ -", "error")
        elif not display:
            flash("Enter your first and last name.", "error")
        elif len(password) < 8:
            flash("Password must be at least 8 characters.", "error")
        elif password != confirm:
            flash("Passwords do not match.", "error")
        else:
            db = get_db()
            exists = db.execute(
                "SELECT id FROM users WHERE username=? COLLATE NOCASE OR email=? COLLATE NOCASE",
                (username, email),
            ).fetchone()
            if exists:
                flash("That username is already taken. Try another.", "error")
            else:
                db.execute(
                    "INSERT INTO users (username, email, password_hash, display_name, first_name, last_name, created_at) VALUES (?,?,?,?,?,?,?)",
                    (username, email, generate_password_hash(password), display or username, first_name or display, last_name, now_iso()),
                )
                db.commit()
                flash(f"Account created. Sign in as {email}.", "success")
                return redirect(url_for("login"))
    return render_template("register.html", form={"first_name": request.form.get("first_name", ""), "last_name": request.form.get("last_name", ""), "username": request.form.get("username", "")})


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ident = request.form.get("identifier", "").strip().removesuffix("@" + EMAIL_DOMAIN)
        password = request.form.get("password", "")
        user = get_db().execute(
            "SELECT * FROM users WHERE username=? COLLATE NOCASE OR email=? COLLATE NOCASE",
            (ident, ident),
        ).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            csrf_token()
            return redirect(url_for("mailbox", folder="inbox"))
        flash("Invalid username or password.", "error")
    return render_template("login.html", identifier=request.form.get("identifier", ""))


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    user = current_user()
    if request.method == "POST":
        action = request.form.get("action", "profile")
        db = get_db()
        if action == "password":
            current_pw = request.form.get("current_password", "")
            new_pw = request.form.get("new_password", "")
            confirm = request.form.get("confirm", "")
            if not check_password_hash(user["password_hash"], current_pw):
                flash("Current password is incorrect.", "error")
            elif len(new_pw) < 8:
                flash("New password must be at least 8 characters.", "error")
            elif new_pw != confirm:
                flash("New passwords do not match.", "error")
            else:
                db.execute("UPDATE users SET password_hash=? WHERE id=?",
                           (generate_password_hash(new_pw), user["id"]))
                db.commit()
                flash("Password changed.", "success")
        else:
            display = request.form.get("display_name", "").strip()
            signature = request.form.get("signature", "").strip()
            db.execute("UPDATE users SET display_name=?, signature=? WHERE id=?",
                       (display or user["username"], signature, user["id"]))
            db.commit()
            flash("Profile saved.", "success")
        return redirect(url_for("profile"))
    return render_template("profile.html", user=user)


# --------------------------------------------------------------------------
# Mail routes
# --------------------------------------------------------------------------

@app.route("/mail/<folder>")
@login_required
def mailbox(folder):
    if folder not in ("inbox", "sent", "drafts", "starred", "trash", "scheduled", "snoozed", "all") and not folder.startswith("label-"):
        abort(404)
    user = current_user()
    q = request.args.get("q", "").strip()
    page = max(1, request.args.get("page", 1, type=int) or 1)
    sql, params = folder_query(folder, user["id"], q)
    db = get_db()
    total = db.execute(f"SELECT COUNT(*) c FROM ({sql})", params).fetchone()["c"]
    rows = db.execute(sql + " LIMIT ? OFFSET ?", params + [PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    return render_template("mailbox.html", folder=folder, emails=rows, q=q,
                           page=page, pages=pages, total=total, has_next=page < pages)


@app.route("/mail/view/<int:email_id>")
@login_required
def view_email(email_id):
    user = current_user()
    db = get_db()
    email, rec, state = mail_access(db, email_id, user["id"])
    if email is None:
        abort(404)
    if email["status"] == "draft":
        return redirect(url_for("compose", draft=email_id))
    if rec is not None and not rec["is_read"]:
        db.execute("UPDATE recipients SET is_read=1 WHERE id=?", (rec["id"],))
        db.commit()
    sender = db.execute("SELECT * FROM users WHERE id=?", (email["sender_id"],)).fetchone()
    is_sender = email["sender_id"] == user["id"]
    to_names = recipient_names(db, email_id, ("to",))
    cc_names = recipient_names(db, email_id, ("cc",))
    bcc_names = recipient_names(db, email_id, ("bcc",)) if is_sender else []
    attachments = db.execute("SELECT * FROM attachments WHERE email_id=?", (email_id,)).fetchall()
    starred = bool((rec and rec["is_starred"]) or (is_sender and state and state["is_starred"]))
    trashed = bool((rec and rec["is_trashed"]) or (is_sender and state and state["is_trashed"]))
    return render_template("view.html", email=email, sender=sender, to_names=to_names,
                           cc_names=cc_names, bcc_names=bcc_names, attachments=attachments,
                           is_sender=is_sender, starred=starred, trashed=trashed)


def build_compose_prefill(db, user):
    prefill = {"to": "", "cc": "", "bcc": "", "subject": "", "body": "", "draft_id": ""}
    draft_id = request.args.get("draft", type=int)
    reply_id = request.args.get("reply", type=int)
    mode = request.args.get("mode", "reply")
    if draft_id:
        email, _rec, _state = mail_access(db, draft_id, user["id"])
        if email is None or email["status"] != "draft" or email["sender_id"] != user["id"]:
            abort(404)
        prefill.update(to=email["draft_to"], cc=email["draft_cc"], bcc=email["draft_bcc"],
                       subject=email["subject"], body=email["body"], draft_id=str(draft_id))
        return prefill
    if reply_id:
        email, rec, _state = mail_access(db, reply_id, user["id"])
        if email is None:
            abort(404)
        sender = db.execute("SELECT * FROM users WHERE id=?", (email["sender_id"],)).fetchone()
        quoted = "\n".join("> " + line for line in (email["body"] or "").splitlines())
        if mode == "forward":
            prefill["subject"] = email["subject"] if email["subject"].lower().startswith("fwd:") else f"Fwd: {email['subject']}"
            prefill["body"] = (f"\n\n---------- Forwarded message ----------\n"
                               f"From: {sender['display_name'] or sender['username']}\n"
                               f"Subject: {email['subject']}\n\n{email['body']}")
            prefill["forward_from"] = str(reply_id)
        else:
            prefill["to"] = sender["username"]
            prefill["subject"] = email["subject"] if email["subject"].lower().startswith("re:") else f"Re: {email['subject']}"
            prefill["body"] = f"\n\nOn {email['created_at']}, {sender['display_name'] or sender['username']} wrote:\n{quoted}"
            if mode == "reply_all":
                others = []
                for r in db.execute(
                    "SELECT u.username FROM recipients r JOIN users u ON u.id=r.user_id "
                    "WHERE r.email_id=? AND r.kind IN ('to','cc')", (reply_id,)
                ).fetchall():
                    if r["username"].lower() not in (user["username"].lower(), sender["username"].lower()):
                        others.append(r["username"])
                prefill["cc"] = ", ".join(others)
    if user["signature"] and not prefill["body"].endswith(user["signature"]):
        prefill["body"] = (prefill["body"] + f"\n\n--\n{user['signature']}") if prefill["body"] else f"\n\n--\n{user['signature']}"
    return prefill


@app.route("/compose", methods=["GET", "POST"])
@login_required
def compose():
    user = current_user()
    db = get_db()
    if request.method == "GET":
        return render_template("compose.html", prefill=build_compose_prefill(db, user))
    action = request.form.get("action", "send"); schedule_at = request.form.get("schedule_at", "").strip().replace("T", " ")
    to_raw = request.form.get("to", "").strip()
    cc_raw = request.form.get("cc", "").strip()
    bcc_raw = request.form.get("bcc", "").strip()
    subject = request.form.get("subject", "").strip()
    body = request.form.get("body", "")
    draft_id = request.form.get("draft_id", type=int)
    forward_from = request.form.get("forward_from", type=int)
    files = request.files.getlist("attachments")
    try:
        if action == "draft":
            if draft_id:
                email, _r, _s = mail_access(db, draft_id, user["id"])
                if email is None or email["sender_id"] != user["id"] or email["status"] != "draft":
                    abort(404)
                db.execute(
                    "UPDATE emails SET subject=?, body=?, draft_to=?, draft_cc=?, draft_bcc=?, created_at=? WHERE id=?",
                    (subject, body, to_raw, cc_raw, bcc_raw, now_iso(), draft_id),
                )
                email_id = draft_id
            else:
                cur = db.execute(
                    "INSERT INTO emails (sender_id, subject, body, status, draft_to, draft_cc, draft_bcc, created_at) "
                    "VALUES (?,?,?,'draft',?,?,?,?)",
                    (user["id"], subject, body, to_raw, cc_raw, bcc_raw, now_iso()),
                )
                email_id = cur.lastrowid
                db.execute("INSERT INTO sender_state (email_id, label) VALUES (?, ?)", (email_id, request.form.get("label", "") if request.form.get("label", "") in dict(LABELS) else ""))
            save_attachments(db, email_id, files)
            db.commit()
            flash("Draft saved.", "success")
            return redirect(url_for("mailbox", folder="drafts"))
        if action == "schedule" and (not schedule_at or schedule_at <= datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")): flash("Pick a future date and time to schedule this email.", "error"); return render_template("compose.html", prefill={"to": to, "cc": cc, "bcc": bcc, "subject": subject, "body": body, "draft_id": str(draft_id or ""), "forward_from": str(forward_from or ""), "schedule_at": schedule_at})  # send / schedule
        to_users, miss_to = resolve_recipients(db, parse_addresses(to_raw))
        cc_users, miss_cc = resolve_recipients(db, parse_addresses(cc_raw))
        bcc_users, miss_bcc = resolve_recipients(db, parse_addresses(bcc_raw))
        missing = miss_to + miss_cc + miss_bcc
        if missing:
            flash("Recipient not found in this system: " + ", ".join(missing), "error")
            return render_template("compose.html", prefill={
                "to": to_raw, "cc": cc_raw, "bcc": bcc_raw, "subject": subject, "body": body,
                "draft_id": str(draft_id or ""), "forward_from": str(forward_from or ""), "schedule_at": schedule_at})
        if not to_users:
            flash("Add at least one recipient in To.", "error")
            return render_template("compose.html", prefill={
                "to": to_raw, "cc": cc_raw, "bcc": bcc_raw, "subject": subject, "body": body,
                "draft_id": str(draft_id or ""), "forward_from": str(forward_from or ""), "schedule_at": schedule_at})
        if draft_id:
            email, _r, _s = mail_access(db, draft_id, user["id"])
            if email is None or email["sender_id"] != user["id"] or email["status"] != "draft":
                abort(404)
            db.execute(
                "UPDATE emails SET subject=?, body=?, status=?, scheduled_at=?, draft_to='', draft_cc='', draft_bcc='', created_at=? WHERE id=?",
                (subject, body, "draft" if action == "schedule" else "sent", schedule_at if action == "schedule" else None, now_iso(), draft_id),
            )
            email_id = draft_id
        else:
            cur = db.execute(
                "INSERT INTO emails (sender_id, subject, body, status, scheduled_at, created_at) VALUES (?,?,?,?,?,?)",
                (user["id"], subject, body, "draft" if action == "schedule" else "sent", schedule_at if action == "schedule" else None, now_iso()),
            )
            email_id = cur.lastrowid
            db.execute("INSERT INTO sender_state (email_id, label) VALUES (?, ?)", (email_id, request.form.get("label", "") if request.form.get("label", "") in dict(LABELS) else ""))
        added = set()
        for kind, group in (("to", to_users), ("cc", cc_users), ("bcc", bcc_users)):
            for u in group:
                if u["id"] in added:
                    continue
                added.add(u["id"])
                db.execute("INSERT INTO recipients (email_id, user_id, kind, label) VALUES (?,?,?,?)",
                           (email_id, u["id"], kind, request.form.get("label", "") if u["id"] == user["id"] and request.form.get("label", "") in dict(LABELS) else ""))
        save_attachments(db, email_id, files)
        if forward_from:
            orig, _r, _s = mail_access(db, forward_from, user["id"])
            if orig is not None:
                for att in db.execute("SELECT * FROM attachments WHERE email_id=?", (forward_from,)).fetchall():
                    db.execute(
                        "INSERT INTO attachments (email_id, filename, stored_name, size, content_type) VALUES (?,?,?,?,?)",
                        (email_id, att["filename"], att["stored_name"], att["size"], att["content_type"]),
                    )
        db.commit()
        flash(f"Scheduled for {schedule_at} (server time)." if action == "schedule" else "Email sent.", "success")
        return redirect(url_for("mailbox", folder="scheduled" if action == "schedule" else "sent"))
    except ValueError as exc:
        db.rollback()
        flash(str(exc), "error")
        return render_template("compose.html", prefill={
            "to": to_raw, "cc": cc_raw, "bcc": bcc_raw, "subject": subject, "body": body,
            "draft_id": str(draft_id or ""), "forward_from": str(forward_from or ""), "schedule_at": schedule_at})


@app.route("/mail/<int:email_id>/action", methods=["POST"])
@login_required
def mail_action(email_id):
    user = current_user()
    db = get_db()
    email, rec, state = mail_access(db, email_id, user["id"])
    if email is None:
        abort(404)
    action = request.form.get("action", "")
    is_sender = email["sender_id"] == user["id"]
    if action == "star":
        if rec is not None:
            db.execute("UPDATE recipients SET is_starred = 1 - is_starred WHERE id=?", (rec["id"],))
        elif is_sender:
            db.execute("UPDATE sender_state SET is_starred = 1 - is_starred WHERE email_id=?", (email_id,))
    elif action == "toggle_read" and rec is not None:
        db.execute("UPDATE recipients SET is_read = 1 - is_read WHERE id=?", (rec["id"],))
    elif action == "trash":
        if rec is not None:
            db.execute("UPDATE recipients SET is_trashed=1 WHERE id=?", (rec["id"],))
        if is_sender:
            db.execute("UPDATE sender_state SET is_trashed=1 WHERE email_id=?", (email_id,))
    elif action == "restore":
        if rec is not None:
            db.execute("UPDATE recipients SET is_trashed=0 WHERE id=?", (rec["id"],))
        if is_sender:
            db.execute("UPDATE sender_state SET is_trashed=0 WHERE email_id=?", (email_id,))
    elif action == "delete":
        if rec is not None:
            db.execute("UPDATE recipients SET is_deleted=1 WHERE id=?", (rec["id"],))
        if is_sender:
            db.execute("UPDATE sender_state SET is_deleted=1 WHERE email_id=?", (email_id,))
    else:
        abort(400) if not extra_mail_action(db, email, rec, user, action, request.form) else None
    db.commit()
    nxt = request.form.get("next") or url_for("mailbox", folder="inbox")
    if not nxt.startswith("/"):
        nxt = url_for("mailbox", folder="inbox")
    return redirect(nxt)


@app.route("/attachment/<int:att_id>")
@login_required
def download_attachment(att_id):
    user = current_user()
    db = get_db()
    att = db.execute("SELECT * FROM attachments WHERE id=?", (att_id,)).fetchone()
    if att is None:
        abort(404)
    email, _r, _s = mail_access(db, att["email_id"], user["id"])
    if email is None:
        abort(404)
    return send_from_directory(UPLOAD_DIR, att["stored_name"], as_attachment=True,
                               download_name=att["filename"])


# --------------------------------------------------------------------------
# Contacts routes
# --------------------------------------------------------------------------

@app.route("/contacts", methods=["GET", "POST"])
@login_required
def contacts():
    user = current_user()
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action", "add")
        if action == "add":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip()
            if not name or not EMAIL_RE.match(email):
                flash("Contact needs a name and a valid email.", "error")
            else:
                db.execute(
                    "INSERT INTO contacts (owner_id, name, email, phone, notes, created_at) VALUES (?,?,?,?,?,?)",
                    (user["id"], name, email, request.form.get("phone", "").strip(),
                     request.form.get("notes", "").strip(), now_iso()),
                )
                db.commit()
                flash("Contact added.", "success")
        elif action == "edit":
            cid = request.form.get("contact_id", type=int)
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip()
            if not name or not EMAIL_RE.match(email):
                flash("Contact needs a name and a valid email.", "error")
            else:
                db.execute(
                    "UPDATE contacts SET name=?, email=?, phone=?, notes=? WHERE id=? AND owner_id=?",
                    (name, email, request.form.get("phone", "").strip(),
                     request.form.get("notes", "").strip(), cid, user["id"]),
                )
                db.commit()
                flash("Contact updated.", "success")
        elif action == "delete":
            db.execute("DELETE FROM contacts WHERE id=? AND owner_id=?",
                       (request.form.get("contact_id", type=int), user["id"]))
            db.commit()
            flash("Contact deleted.", "success")
        return redirect(url_for("contacts"))
    q = request.args.get("q", "").strip()
    if q:
        like = f"%{q}%"
        rows = db.execute(
            "SELECT * FROM contacts WHERE owner_id=? AND (name LIKE ? OR email LIKE ? OR phone LIKE ?) ORDER BY name",
            (user["id"], like, like, like),
        ).fetchall()
    else:
        rows = db.execute("SELECT * FROM contacts WHERE owner_id=? ORDER BY name", (user["id"],)).fetchall()
    edit_id = request.args.get("edit", type=int)
    editing = None
    if edit_id:
        editing = db.execute("SELECT * FROM contacts WHERE id=? AND owner_id=?",
                             (edit_id, user["id"])).fetchone()
    return render_template("contacts.html", contacts=rows, q=q, editing=editing)


init_db()

if __name__ == "__main__":
    init_db()
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=False)
# --- Gmail-like extras: schedule send, snooze, labels, calendar ---
LABELS = [("Work", "#1a73e8"), ("Personal", "#188038"), ("Finance", "#f9ab00"), ("Travel", "#9334e6"), ("Urgent", "#d93025")]
EVENT_COLORS = ["#1a73e8", "#188038", "#f9ab00", "#9334e6", "#d93025", "#e8710a"]


def ensure_feature_schema(db):
    for table, cols in (
        ("emails", (("scheduled_at", "TEXT"),)),
        ("recipients", (("label", "TEXT NOT NULL DEFAULT ''"), ("snoozed_until", "TEXT"))),
        ("sender_state", (("label", "TEXT NOT NULL DEFAULT ''"), ("snoozed_until", "TEXT"))),
    ):
        existing = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        for col, ddl in cols:
            if existing and col not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    db.execute(
        "CREATE TABLE IF NOT EXISTS events ("
        "id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, title TEXT NOT NULL, "
        "description TEXT NOT NULL DEFAULT '', starts_at TEXT NOT NULL, "
        "ends_at TEXT NOT NULL DEFAULT '', color TEXT NOT NULL DEFAULT '#1a73e8', "
        "created_at TEXT NOT NULL)"
    )


def feature_folder_query(folder, user_id, search, like, q):
    likes = [like] * 4 if q else []
    if folder == "scheduled":
        sql = ("SELECT e.*, u.username AS sender_name, u.display_name AS sender_display, "
               "1 AS is_read, s.is_starred, 'to' AS kind, s.label AS label, '' AS snoozed_until FROM emails e "
               "JOIN sender_state s ON s.email_id=e.id JOIN users u ON u.id=e.sender_id "
               "WHERE e.sender_id=? AND e.status='draft' AND e.scheduled_at IS NOT NULL "
               "AND s.is_trashed=0 AND s.is_deleted=0" + search)
        return sql + " ORDER BY e.scheduled_at ASC, e.id DESC", [user_id] + likes
    if folder == "snoozed":
        sql = ("SELECT e.*, u.username AS sender_name, u.display_name AS sender_display, "
               "r.is_read, r.is_starred, r.kind, r.label AS label, r.snoozed_until AS snoozed_until FROM emails e "
               "JOIN recipients r ON r.email_id=e.id JOIN users u ON u.id=e.sender_id "
               "WHERE r.user_id=? AND e.status='sent' AND r.snoozed_until>datetime('now') "
               "AND r.is_trashed=0 AND r.is_deleted=0" + search)
        return sql + " ORDER BY r.snoozed_until ASC, e.id DESC", [user_id] + likes
    label = folder[6:] or "%"
    sql = ("SELECT e.*, u.username AS sender_name, u.display_name AS sender_display, "
           "r.is_read, r.is_starred, r.kind, r.label AS label, r.snoozed_until AS snoozed_until FROM emails e "
           "JOIN recipients r ON r.email_id=e.id JOIN users u ON u.id=e.sender_id "
           "WHERE r.user_id=? AND r.label LIKE ? AND r.is_deleted=0" + search +
           " UNION ALL "
           "SELECT e.*, u.username, u.display_name, 1, s.is_starred, 'to', s.label, s.snoozed_until FROM emails e "
           "JOIN sender_state s ON s.email_id=e.id JOIN users u ON u.id=e.sender_id "
           "WHERE e.sender_id=? AND s.label LIKE ? AND s.is_deleted=0" + search)
    params = [user_id, label] + likes + [user_id, label] + likes
    return sql + " ORDER BY created_at DESC, id DESC", params


def extra_mail_action(db, email, rec, user, action, form):
    if action == "snooze" and rec:
        until = form.get("snooze_until", "").strip().replace("T", " ")
        if not until:
            until = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d 09:00")
        db.execute("UPDATE recipients SET snoozed_until=?, is_read=1 WHERE email_id=? AND user_id=?",
                   (until, email["id"], user["id"]))
        flash(f"Snoozed until {until} (server time).", "success")
        return True
    if action == "unsnooze" and rec:
        db.execute("UPDATE recipients SET snoozed_until=NULL WHERE email_id=? AND user_id=?",
                   (email["id"], user["id"]))
        flash("Moved back to Inbox.", "success")
        return True
    if action == "label":
        label = form.get("label", "")
        if label and label not in dict(LABELS):
            return False
        if rec:
            db.execute("UPDATE recipients SET label=? WHERE email_id=? AND user_id=?",
                       (label, email["id"], user["id"]))
        else:
            db.execute("INSERT OR IGNORE INTO sender_state (email_id) VALUES (?)", (email["id"],))
            db.execute("UPDATE sender_state SET label=? WHERE email_id=?", (label, email["id"]))
        flash(f"Label set to {label}." if label else "Label removed.", "success")
        return True
    if action == "send_now" and email["sender_id"] == user["id"]:
        db.execute("UPDATE emails SET status='sent', scheduled_at=NULL, created_at=? WHERE id=?",
                   (now_iso(), email["id"]))
        flash("Scheduled email sent now.", "success")
        return True
    if action == "cancel_schedule" and email["sender_id"] == user["id"]:
        db.execute("UPDATE emails SET scheduled_at=NULL WHERE id=?", (email["id"],))
        flash("Schedule cancelled; saved as draft.", "success")
        return True
    return False


@app.before_request
def process_due_scheduled():
    try:
        db = get_db()
        ensure_feature_schema(db)
        cur = db.execute(
            "UPDATE emails SET status='sent', created_at=scheduled_at, scheduled_at=NULL "
            "WHERE status='draft' AND scheduled_at IS NOT NULL AND scheduled_at<=datetime('now')")
        if cur.rowcount:
            db.commit()
    except Exception:
        pass


@app.route("/calendar", methods=["GET", "POST"])
@login_required
def calendar():
    user = current_user()
    db = get_db()
    ensure_feature_schema(db)
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        starts_at = request.form.get("starts_at", "").strip().replace("T", " ")
        ends_at = request.form.get("ends_at", "").strip().replace("T", " ")
        color = request.form.get("color", "#1a73e8")
        if color not in EVENT_COLORS:
            color = EVENT_COLORS[0]
        if not title or not starts_at:
            flash("Event needs a title and a start date/time.", "error")
        else:
            db.execute(
                "INSERT INTO events (user_id, title, description, starts_at, ends_at, color, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (user["id"], title, request.form.get("description", "").strip(),
                 starts_at, ends_at, color, now_iso()))
            db.commit()
            flash("Event added to your calendar.", "success")
        return redirect(url_for("calendar"))
    events = db.execute(
        "SELECT * FROM events WHERE user_id=? ORDER BY starts_at ASC, id DESC",
        (user["id"],)).fetchall()
    return render_template("calendar.html", events=events, event_colors=EVENT_COLORS)


@app.route("/calendar/<int:event_id>/delete", methods=["POST"])
@login_required
def calendar_delete(event_id):
    user = current_user()
    db = get_db()
    ensure_feature_schema(db)
    db.execute("DELETE FROM events WHERE id=? AND user_id=?", (event_id, user["id"]))
    db.commit()
    flash("Event deleted.", "success")
    return redirect(url_for("calendar"))




# --- Gmail-style drawer folders: All inboxes, Primary, Promotions, Social,
# Updates, All labels, Important, Purchases, Outbox (plus existing folders) ---
GMAIL_NEW_FOLDERS = (
    "all-inboxes", "primary", "promotions", "social", "updates",
    "all-labels", "important", "purchases", "outbox",
)
GMAIL_FOLDERS = (
    "all-inboxes", "primary", "promotions", "social", "updates", "all-labels",
    "starred", "snoozed", "important", "purchases", "sent", "scheduled",
    "outbox", "drafts", "trash",
)
_GMAIL_PROMO_WORDS = ("promotion", "offer", "sale", "discount", "deal", "newsletter", "% off", "coupon", "shop now", "limited time")
_GMAIL_SOCIAL_WORDS = ("social", "follower", "friend request", "mentioned you", "liked your", "commented", "new connection", "invitation to connect")
_GMAIL_UPDATE_WORDS = ("update", "notification", "alert", "security", "statement", "reminder", "confirmation code", "verify your", "account activity")
_GMAIL_PURCHASE_WORDS = ("order", "receipt", "invoice", "purchase", "payment", "shipped", "delivery", "booking", "ticket", "refund")
_GMAIL_IMPORTANT_WORDS = ("urgent", "important", "action required", "asap")


def _gmail_keyword_clause(words):
    clause = " OR ".join(
        "LOWER(e.subject || ' ' || e.body || ' ' || COALESCE(r.label, '')) LIKE ?"
        for _ in words
    )
    return "(" + clause + ")", ["%" + word + "%" for word in words]


def _gmail_search_clause(q):
    if not q:
        return "", []
    like = "%" + q.lower() + "%"
    clause = (
        " AND (LOWER(e.subject) LIKE ? OR LOWER(e.body) LIKE ?"
        " OR LOWER(su.username) LIKE ?"
        " OR LOWER(COALESCE(su.display_name, '')) LIKE ?)"
    )
    return clause, [like, like, like, like]


def folder_query(folder, user_id, q=""):
    """Return (sql, params) listing mail for a Gmail-style folder."""
    search, search_params = _gmail_search_clause((q or "").strip())
    recipient_select = (
        "SELECT e.id, e.subject, e.body, e.created_at, e.scheduled_at, e.status, "
        "su.username AS sender_name, su.display_name AS sender_display, "
        "r.is_read, r.is_starred, r.label, r.snoozed_until "
        "FROM emails e JOIN users su ON su.id = e.sender_id "
        "JOIN recipients r ON r.email_id = e.id "
    )
    sender_select = (
        "SELECT e.id, e.subject, e.body, e.created_at, e.scheduled_at, e.status, "
        "su.username AS sender_name, su.display_name AS sender_display, "
        "1 AS is_read, COALESCE(ss.is_starred, 0) AS is_starred, "
        "COALESCE(ss.label, '') AS label, NULL AS snoozed_until "
        "FROM emails e JOIN users su ON su.id = e.sender_id "
        "LEFT JOIN sender_state ss ON ss.email_id = e.id "
    )
    inbox_where = (
        "WHERE r.user_id = ? AND r.is_trashed = 0 AND r.is_deleted = 0 "
        "AND e.status = 'sent' "
        "AND (r.snoozed_until IS NULL OR r.snoozed_until <= datetime('now'))"
    )
    promo, promo_params = _gmail_keyword_clause(_GMAIL_PROMO_WORDS)
    social, social_params = _gmail_keyword_clause(_GMAIL_SOCIAL_WORDS)
    updates, update_params = _gmail_keyword_clause(_GMAIL_UPDATE_WORDS)
    promo_cond = "(" + promo + " OR r.label = 'Promotions')"
    social_cond = "(" + social + " OR r.label = 'Social')"
    update_cond = "(" + updates + " OR r.label = 'Finance')"

    def recipient(where, params):
        return recipient_select + where + search + " ORDER BY e.created_at DESC, e.id DESC", params + search_params

    def sender(where, params):
        return sender_select + where + search + " ORDER BY e.created_at DESC, e.id DESC", params + search_params

    def union(recipient_where, recipient_params, sender_where, sender_params):
        sql = (
            recipient_select + recipient_where + search
            + " UNION " + sender_select + sender_where + search
            + " ORDER BY created_at DESC, id DESC"
        )
        return sql, recipient_params + search_params + sender_params + search_params

    if folder in ("inbox", "all-inboxes"):
        return recipient(inbox_where, [user_id])
    if folder == "primary":
        where = inbox_where + " AND NOT " + promo_cond + " AND NOT " + social_cond + " AND NOT " + update_cond
        return recipient(where, [user_id] + promo_params + social_params + update_params)
    if folder == "promotions":
        return recipient(inbox_where + " AND " + promo_cond, [user_id] + promo_params)
    if folder == "social":
        return recipient(inbox_where + " AND " + social_cond, [user_id] + social_params)
    if folder == "updates":
        return recipient(inbox_where + " AND " + update_cond, [user_id] + update_params)
    if folder == "important":
        words, word_params = _gmail_keyword_clause(_GMAIL_IMPORTANT_WORDS)
        where = (
            "WHERE r.user_id = ? AND r.is_trashed = 0 AND r.is_deleted = 0 "
            "AND e.status = 'sent' AND (r.is_starred = 1 OR r.label = 'Important' OR " + words + ")"
        )
        return recipient(where, [user_id] + word_params)
    if folder == "purchases":
        words, word_params = _gmail_keyword_clause(_GMAIL_PURCHASE_WORDS)
        return recipient(inbox_where + " AND (" + words + " OR r.label = 'Purchases')", [user_id] + word_params)
    if folder == "snoozed":
        where = (
            "WHERE r.user_id = ? AND r.is_trashed = 0 AND r.is_deleted = 0 "
            "AND e.status = 'sent' AND r.snoozed_until IS NOT NULL "
            "AND r.snoozed_until > datetime('now')"
        )
        return recipient(where, [user_id])
    if folder == "sent":
        where = "WHERE e.sender_id = ? AND e.status = 'sent' AND COALESCE(ss.is_trashed, 0) = 0 AND COALESCE(ss.is_deleted, 0) = 0"
        return sender(where, [user_id])
    if folder == "scheduled":
        where = "WHERE e.sender_id = ? AND e.status = 'draft' AND e.scheduled_at IS NOT NULL AND COALESCE(ss.is_deleted, 0) = 0"
        return sender(where, [user_id])
    if folder == "outbox":
        where = (
            "WHERE e.sender_id = ? AND e.status = 'draft' AND e.scheduled_at IS NOT NULL "
            "AND replace(e.scheduled_at, 'T', ' ') > datetime('now') "
            "AND COALESCE(ss.is_deleted, 0) = 0"
        )
        return sender(where, [user_id])
    if folder == "drafts":
        where = "WHERE e.sender_id = ? AND e.status = 'draft' AND e.scheduled_at IS NULL AND COALESCE(ss.is_deleted, 0) = 0"
        return sender(where, [user_id])
    if folder == "starred":
        return union(
            "WHERE r.user_id = ? AND r.is_starred = 1 AND r.is_trashed = 0 AND r.is_deleted = 0 AND e.status = 'sent'",
            [user_id],
            "WHERE e.sender_id = ? AND COALESCE(ss.is_starred, 0) = 1 AND COALESCE(ss.is_trashed, 0) = 0 AND COALESCE(ss.is_deleted, 0) = 0",
            [user_id],
        )
    if folder == "trash":
        return union(
            "WHERE r.user_id = ? AND r.is_trashed = 1 AND r.is_deleted = 0",
            [user_id],
            "WHERE e.sender_id = ? AND COALESCE(ss.is_trashed, 0) = 1 AND COALESCE(ss.is_deleted, 0) = 0",
            [user_id],
        )
    if folder == "all-labels":
        return union(
            "WHERE r.user_id = ? AND COALESCE(r.label, '') <> '' AND r.is_trashed = 0 AND r.is_deleted = 0 AND e.status = 'sent'",
            [user_id],
            "WHERE e.sender_id = ? AND COALESCE(ss.label, '') <> '' AND COALESCE(ss.is_trashed, 0) = 0 AND COALESCE(ss.is_deleted, 0) = 0 AND e.status = 'sent'",
            [user_id],
        )
    if folder.startswith("label-"):
        label = folder[6:]
        return union(
            "WHERE r.user_id = ? AND r.label = ? AND r.is_trashed = 0 AND r.is_deleted = 0 AND e.status = 'sent'",
            [user_id, label],
            "WHERE e.sender_id = ? AND ss.label = ? AND COALESCE(ss.is_trashed, 0) = 0 AND COALESCE(ss.is_deleted, 0) = 0 AND e.status = 'sent'",
            [user_id, label],
        )
    # "all" and anything unknown: every sent message the user can see.
    return union(
        "WHERE r.user_id = ? AND r.is_trashed = 0 AND r.is_deleted = 0 AND e.status = 'sent'",
        [user_id],
        "WHERE e.sender_id = ? AND COALESCE(ss.is_trashed, 0) = 0 AND COALESCE(ss.is_deleted, 0) = 0 AND e.status = 'sent'",
        [user_id],
    )


@app.context_processor
def inject_gmail_counts():
    user_id = session.get("user_id")
    if not user_id:
        return {"counts": {}}
    db = get_db()
    unread_folders = {"inbox", "all-inboxes", "primary", "promotions", "social", "updates"}
    counts = {}
    for folder in ("inbox",) + GMAIL_FOLDERS:
        sql, params = folder_query(folder, user_id)
        suffix = " WHERE is_read = 0" if folder in unread_folders else ""
        row = db.execute("SELECT COUNT(*) AS c FROM (" + sql.rsplit(" ORDER BY", 1)[0] + ")" + suffix, params).fetchone()
        counts[folder] = row["c"] if row else 0
    return {"counts": counts}


_gmail_original_mailbox = app.view_functions.get("mailbox")


def _gmail_mailbox(folder):
    if folder not in GMAIL_NEW_FOLDERS:
        return _gmail_original_mailbox(folder)
    user_id = session.get("user_id")
    if not user_id:
        return redirect(url_for("login"))
    q = request.args.get("q", "").strip()
    page = max(1, request.args.get("page", 1, type=int) or 1)
    per_page = 20
    db = get_db()
    sql, params = folder_query(folder, user_id, q)
    total_row = db.execute("SELECT COUNT(*) AS c FROM (" + sql.rsplit(" ORDER BY", 1)[0] + ")", params).fetchone()
    total = total_row["c"] if total_row else 0
    emails = db.execute(
        sql + " LIMIT ? OFFSET ?", params + [per_page, (page - 1) * per_page]
    ).fetchall()
    return render_template(
        "mailbox.html",
        emails=emails,
        folder=folder,
        q=q,
        page=page,
        has_next=page * per_page < total,
        total=total,
        labels=dict(LABELS),
        label_colors=dict(LABELS),
    )


if _gmail_original_mailbox is not None:
    app.view_functions["mailbox"] = _gmail_mailbox
