"""Gmail mobile drawer sidebar and category folder tests."""
import re

from test_app import client, csrf, login, logout, send_mail  # noqa: F401  (client is a fixture)

SIDEBAR_ORDER = [
    "All inboxes", "Primary", "Promotions", "Social", "Updates", "All labels",
    "Starred", "Snoozed", "Important", "Purchases", "Sent", "Scheduled",
    "Outbox", "Drafts", "Trash", "Calendar", "Contacts", "Theme",
]


def register_user(client, username):
    token = csrf(client, "/register")
    return client.post("/register", data={
        "csrf_token": token,
        "username": username,
        "first_name": username.title(),
        "last_name": "Tester",
        "display_name": username.title() + " Tester",
        "password": "secret123",
        "confirm_password": "secret123",
    }, follow_redirects=True)


def seed_mailbox(client):
    register_user(client, "alice")
    logout(client)
    register_user(client, "bob")
    login(client, "bob")
    send_mail(client, "alice", "Lunch tomorrow", "See you at noon")
    send_mail(client, "alice", "Weekend sale: 50% off", "Use this coupon offer")
    send_mail(client, "alice", "You have a new follower", "Someone mentioned you")
    send_mail(client, "alice", "Security alert", "Account activity update")
    send_mail(client, "alice", "Your order receipt", "Payment for your purchase")
    send_mail(client, "alice", "Urgent: action required", "Please reply soon")
    logout(client)
    login(client, "alice")


def test_gmail_sidebar_order_icons_and_primary_pill(client):
    seed_mailbox(client)
    response = client.get("/mail/inbox")
    assert response.status_code == 200
    html = response.data.decode()
    positions = [html.index(">" + label + "<") for label in SIDEBAR_ORDER]
    assert positions == sorted(positions), "sidebar items are not in Gmail drawer order"
    assert 'class="menu-toggle"' in html
    assert 'aria-controls="gmail-drawer"' in html
    assert html.count("<span></span>") >= 3
    assert html.count('class="nav-icon"') >= len(SIDEBAR_ORDER)
    assert re.search(r'class="nav-item active" data-folder="primary"', html)
    assert 'class="nav-count"' in html
    assert 'placeholder="Search in mail"' in html
    assert '>Primary</h1>' in html
    assert 'class="mobile-compose"' in html
    assert 'class="mobile-bottom-nav"' in html


def test_gmail_category_folders(client):
    seed_mailbox(client)
    primary = client.get("/mail/primary")
    assert primary.status_code == 200
    assert b"Lunch tomorrow" in primary.data
    assert b"Weekend sale" not in primary.data
    assert b"new follower" not in primary.data
    assert b"Security alert" not in primary.data
    promotions = client.get("/mail/promotions")
    assert b"Weekend sale" in promotions.data
    assert b"Lunch tomorrow" not in promotions.data
    social = client.get("/mail/social")
    assert b"new follower" in social.data
    updates = client.get("/mail/updates")
    assert b"Security alert" in updates.data
    purchases = client.get("/mail/purchases")
    assert b"order receipt" in purchases.data
    important = client.get("/mail/important")
    assert b"Urgent: action required" in important.data
    all_inboxes = client.get("/mail/all-inboxes")
    for subject in (b"Lunch tomorrow", b"Weekend sale", b"new follower", b"Security alert"):
        assert subject in all_inboxes.data


def test_all_gmail_drawer_folders_load(client):
    seed_mailbox(client)
    for folder in ("all-inboxes", "primary", "promotions", "social", "updates",
                   "all-labels", "starred", "snoozed", "important", "purchases",
                   "sent", "scheduled", "outbox", "drafts", "trash"):
        response = client.get("/mail/" + folder)
        assert response.status_code == 200, folder
    assert client.get("/calendar").status_code == 200
    assert client.get("/contacts").status_code == 200


def test_gmail_drawer_styles(client):
    css = client.get("/static/style.css")
    assert css.status_code == 200
    assert b".gmail-drawer .nav-item.active" in css.data
    assert b"#c2e7ff" in css.data
    assert b"translateX(-106%)" in css.data
    assert b".mobile-bottom-nav" in css.data
