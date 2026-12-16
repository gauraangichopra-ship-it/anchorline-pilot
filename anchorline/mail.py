"""Gmail SMTP/IMAP with an app password (stdlib only)."""
import email
import email.policy
import imaplib
import os
import smtplib
from email.message import EmailMessage
from email.utils import parseaddr

USER = os.environ.get("MAIL_USER", "").strip()
PASSWORD = os.environ.get("MAIL_APP_PASSWORD", "").replace(" ", "").strip()  # Google shows it with spaces
KARTHIK = os.environ.get("KARTHIK_EMAIL", "squad_1@pg27.mesaschool.co").lower()


def send(subject, body, to=KARTHIK, reply_to_id=None):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = USER, to, subject
    if reply_to_id:
        m["In-Reply-To"] = m["References"] = reply_to_id
    m.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(USER, PASSWORD)
        s.send_message(m)


def _body(msg):
    part = msg.get_body(preferencelist=("plain", "html")) if msg.is_multipart() else msg
    return part.get_content() if part else ""


def unread():
    """Yield every unread email once (marks it read). `trusted` = really from Karthik's address."""
    domain = KARTHIK.split("@")[1]
    with imaplib.IMAP4_SSL("imap.gmail.com") as im:
        im.login(USER, PASSWORD)
        im.select("INBOX")
        # Only touch mail claiming to be from Karthik: the rest of a personal inbox stays unread and unlogged.
        _, ids = im.search(None, "UNSEEN", "FROM", f'"{KARTHIK}"')
        for i in ids[0].split():
            _, data = im.fetch(i, "(RFC822)")  # fetching marks it \Seen
            msg = email.message_from_bytes(data[0][1], policy=email.policy.default)
            sender = parseaddr(msg.get("From", ""))[1].lower()
            auth = " ".join(msg.get_all("Authentication-Results", [])).lower()
            # From: is trivially forged; require Gmail's own DKIM/SPF verdict for Karthik's domain.
            authed = (f"dkim=pass header.i=@{domain}" in auth) or (f"spf=pass" in auth and f"@{domain}" in auth)
            # Mail inside the same Google Workspace can arrive with no auth header; outside mail always has one.
            authed = authed or (not auth and USER.lower().endswith("@" + domain))
            yield {"id": msg.get("Message-ID", ""), "from": sender, "subject": msg.get("Subject", ""),
                   "date": msg.get("Date", ""), "body": _body(msg), "trusted": sender == KARTHIK and authed}
