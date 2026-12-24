"""Email server details through the SMTP server in the mail section of the configuration."""
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import List

ADDRESS = re.compile(r"^[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\"]+$")
MAX_RECIPIENTS = 20


class MailError(RuntimeError):
    pass


def enabled(cfg: dict) -> bool:
    return bool(cfg["mail"].get("host") and cfg["mail"].get("from_address"))


def recipients(cfg: dict, text: str) -> List[str]:
    out = list(dict.fromkeys(p.strip() for p in re.split(r"[,;\s]+", text or "") if p.strip()))
    if not out:
        raise MailError("Enter an email address.")
    if len(out) > MAX_RECIPIENTS:
        raise MailError("Send to %d people or fewer." % MAX_RECIPIENTS)
    domains = [d.lower().lstrip("@") for d in cfg["mail"].get("allowed_domains") or []]
    for address in out:
        if not ADDRESS.match(address):
            raise MailError("%s is not a valid email address." % address)
        if domains and address.rsplit("@", 1)[1].lower() not in domains:
            raise MailError("Edge may only send to: %s." % ", ".join(domains))
    return out


def send(cfg: dict, to: List[str], subject: str, body: str, reply_to: str, name: str, mime: str, data: bytes) -> None:
    mail = cfg["mail"]
    if not enabled(cfg):
        raise MailError("Email is not set up yet. Fill in the mail section of the Edge configuration.")
    msg = EmailMessage()
    msg["Subject"] = " ".join(subject.split())[:200]
    msg["From"] = formataddr((mail.get("from_name") or "Edge", mail["from_address"]))
    msg["To"] = ", ".join(to)
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["Message-ID"] = make_msgid(domain=mail["from_address"].split("@")[-1])
    msg.set_content(body)
    main, _, sub = mime.partition("/")
    msg.add_attachment(data, maintype=main, subtype=sub, filename=name)
    timeout, port = int(mail.get("timeout_seconds") or 20), int(mail.get("port") or 25)
    try:
        if mail.get("ssl"):
            server = smtplib.SMTP_SSL(mail["host"], port, timeout=timeout, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(mail["host"], port, timeout=timeout)
        with server:
            if not mail.get("ssl") and mail.get("starttls", True):
                server.ehlo()
                if server.has_extn("starttls"):  # many internal relays have none, and then it goes plain
                    server.starttls(context=ssl.create_default_context())
            if mail.get("username"):
                server.login(mail["username"], mail.get("password") or "")
            server.send_message(msg, to_addrs=to)
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError("The mail server refused the message or could not be reached: %s" % exc) from exc
