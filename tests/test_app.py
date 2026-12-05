import io
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["EMAIL_SYSTEM_DB"] = "/tmp/email_system_test.db"
os.environ["EMAIL_SYSTEM_UPLOADS"] = "/tmp/email_system_test_uploads"
os.environ["EMAIL_SYSTEM_SECRET"] = "test-secret"

import app as app_module  # noqa: E402


@pytest.fixture()
def client():
    if os.path.exists("/tmp/email_system_test.db"):
        os.remove("/tmp/email_system_test.db")
    app_module.init_db()
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        yield c


def csrf(client):
    with client.session_transaction() as s:
        return s.get("csrf", "")


def register(client, username, email, password="password123"):
    client.get("/register")
    return client.post("/register", data={
        "csrf_token": csrf(client), "username": username, "email": email,
        "display_name": username.title(), "password": password, "confirm": password,
    }, follow_redirects=True)


def login(client, ident, password="password123"):
    client.get("/login")
    return client.post("/login", data={
        "csrf_token": csrf(client), "identifier": ident, "password": password,
    }, follow_redirects=True)


def logout(client):
    return client.post("/logout", data={"csrf_token": csrf(client)}, follow_redirects=True)


def send_mail(client, to, subject, body, cc="", bcc="", attachment=None):
    client.get("/compose")
    data = {"csrf_token": csrf(client), "action": "send", "to": to, "cc": cc,
            "bcc": bcc, "subject": subject, "body": body, "draft_id": "", "forward_from": ""}
    if attachment:
        data["attachments"] = (io.BytesIO(attachment), "note.txt")
    return client.post("/compose", data=data, content_type="multipart/form-data", follow_redirects=True)


def test_register_and_login(client):
    r = register(client, "alice", "alice@example.com")
    assert b"Account created" in r.data
    r = login(client, "alice")
    assert b"Inbox" in r.data
    r = register(client, "alice", "alice2@example.com")
    assert b"already registered" in r.data


def test_send_receive_cc_bcc_visibility(client):
    register(client, "alice", "alice@example.com")
    register(client, "bob", "bob@example.com")
    register(client, "carol", "carol@example.com")
    login(client, "alice")
    r = send_mail(client, "bob", "Hello team", "Meeting at 5", cc="carol", bcc="")
    assert b"Email sent" in r.data
    logout(client)
    login(client, "bob")
    r = client.get("/mail/inbox")
    assert b"Hello team" in r.data
    logout(client)
    login(client, "carol")
    assert b"Hello team" in client.get("/mail/inbox").data
    logout(client)
    # BCC: hidden from To recipient, visible to sender
    login(client, "alice")
    send_mail(client, "bob", "Secret copy", "bcc test", bcc="carol")
    sent = client.get("/mail/sent").data
    assert b"Secret copy" in sent
    logout(client)
    login(client, "bob")
    inbox = client.get("/mail/inbox").data
    assert b"Secret copy" in inbox
    # open the mail and confirm BCC name not shown to bob
    import re
    m = re.search(rb"/mail/view/(\d+)", inbox)
    view = client.get(f"/mail/view/{m.group(1).decode()}").data
    assert b"BCC:" not in view
    logout(client)
    login(client, "carol")
    assert b"Secret copy" in client.get("/mail/inbox").data


def test_unknown_recipient_rejected(client):
    register(client, "alice", "alice@example.com")
    login(client, "alice")
    r = send_mail(client, "nobody", "Hi", "body")
    assert b"Recipient not found" in r.data


def test_drafts(client):
    register(client, "alice", "alice@example.com")
    register(client, "bob", "bob@example.com")
    login(client, "alice")
    client.get("/compose")
    r = client.post("/compose", data={
        "csrf_token": csrf(client), "action": "draft", "to": "bob", "cc": "", "bcc": "",
        "subject": "Draft one", "body": "later", "draft_id": "", "forward_from": "",
    }, content_type="multipart/form-data", follow_redirects=True)
    assert b"Draft saved" in r.data
    assert b"Draft one" in client.get("/mail/drafts").data
    logout(client)
    login(client, "bob")
    assert b"Draft one" not in client.get("/mail/inbox").data


def test_trash_restore_and_search(client):
    register(client, "alice", "alice@example.com")
    register(client, "bob", "bob@example.com")
    login(client, "alice")
    send_mail(client, "bob", "Quarterly report", "numbers inside")
    logout(client)
    login(client, "bob")
    assert b"Quarterly report" in client.get("/mail/inbox?q=Quarterly").data
    assert b"Quarterly report" not in client.get("/mail/inbox?q=zzznope").data
    import re
    inbox = client.get("/mail/inbox").data
    mid = re.search(rb"/mail/view/(\d+)", inbox).group(1).decode()
    client.post(f"/mail/{mid}/action", data={"csrf_token": csrf(client), "action": "trash", "next": "/mail/inbox"})
    assert b"Quarterly report" not in client.get("/mail/inbox").data
    assert b"Quarterly report" in client.get("/mail/trash").data
    client.post(f"/mail/{mid}/action", data={"csrf_token": csrf(client), "action": "restore", "next": "/mail/trash"})
    assert b"Quarterly report" in client.get("/mail/inbox").data


def test_contacts_crud(client):
    register(client, "alice", "alice@example.com")
    login(client, "alice")
    client.get("/contacts")
    r = client.post("/contacts", data={
        "csrf_token": csrf(client), "action": "add", "name": "Bob Smith",
        "email": "bob@example.com", "phone": "123", "notes": "friend",
    }, follow_redirects=True)
    assert b"Bob Smith" in r.data
    assert b"Bob Smith" in client.get("/contacts?q=Bob").data
    assert b"Bob Smith" not in client.get("/contacts?q=Zzz").data


def test_attachment_round_trip(client):
    register(client, "alice", "alice@example.com")
    register(client, "bob", "bob@example.com")
    login(client, "alice")
    r = send_mail(client, "bob", "With file", "see attached", attachment=b"hello attachment")
    assert b"Email sent" in r.data
    logout(client)
    login(client, "bob")
    import re
    inbox = client.get("/mail/inbox").data
    mid = re.search(rb"/mail/view/(\d+)", inbox).group(1).decode()
    view = client.get(f"/mail/view/{mid}").data
    assert b"note.txt" in view
    aid = re.search(rb"/attachment/(\d+)", view).group(1).decode()
    dl = client.get(f"/attachment/{aid}")
    assert dl.data == b"hello attachment"


def test_password_change(client):
    register(client, "alice", "alice@example.com")
    login(client, "alice")
    client.get("/profile")
    r = client.post("/profile", data={
        "csrf_token": csrf(client), "action": "password",
        "current_password": "password123", "new_password": "newpassword9", "confirm": "newpassword9",
    }, follow_redirects=True)
    assert b"Password changed" in r.data
    logout(client)
    r = login(client, "alice", "newpassword9")
    assert b"Inbox" in r.data
