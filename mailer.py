import os
import smtplib
import sys
from email.message import EmailMessage


def send_mail(to, subject, body):
    host = os.environ.get("SMTP_HOST")
    from_addr = os.environ.get("SMTP_FROM", "support@prepfornursingexams.com")
    if not host:
        print(f"[DEV MAIL] To={to} Subject={subject}\n{body}", file=sys.stdout)
        return True
    message = EmailMessage()
    message["From"] = from_addr
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    port = int(os.environ.get("SMTP_PORT", "587"))
    with smtplib.SMTP(host, port, timeout=10) as smtp:
        smtp.ehlo()
        smtp.starttls()
        username = os.environ.get("SMTP_USERNAME")
        password = os.environ.get("SMTP_PASSWORD")
        if username:
            smtp.login(username, password or "")
        smtp.send_message(message)
    return True


def send_password_reset(email, reset_url):
    body = f"A password reset was requested.\n\nUse this link: {reset_url}\n\nIf you did not request this, ignore this message."
    return send_mail(email, "Reset your PrepForNursingExams password", body)


def send_study_nudge(email, subject, message):
    return send_mail(email, subject or "Your study nudge", message)
