"""TLS-only, single-recipient SMTP pilot. No credentials in the database."""
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate
from email_validator import validate_email, EmailNotValidError
from enum import Enum
import os
import re
import smtplib
import ssl
from urllib.parse import quote, urlsplit

SMTP_TIMEOUT_SECONDS = 5


class SMTPOutcome(Enum):
    ACCEPTED = "accepted"
    REJECTED_TRANSIENT = "rejected_transient"
    REJECTED_PERMANENT = "rejected_permanent"
    UNKNOWN = "unknown"


def pilot_enabled(env=None):
    env = os.environ if env is None else env
    return env.get("THEMATIC_EMAIL_PILOT_ENABLED", "").lower() == "true"


def pilot_schedule_enabled(env=None):
    env = os.environ if env is None else env
    return pilot_enabled(env) and env.get("THEMATIC_EMAIL_PILOT_SCHEDULE_ENABLED", "").lower() == "true"


def _mailbox(value):
    # One ASCII envelope address; no display names, lists or injected headers.
    if not value or value != value.strip() or not value.isascii() or any(c in value for c in "\r\n"):
        raise ValueError("Invalid pilot mail configuration")
    try:
        validate_email(value, check_deliverability=False, allow_smtputf8=False, test_environment=True)
    except EmailNotValidError:
        raise ValueError("Invalid pilot mail configuration") from None
    return value


@dataclass(frozen=True)
class SMTPPilot:
    owner_id: int
    recipient: str = field(repr=False)
    host: str
    port: int
    security: str
    username: str = field(repr=False)
    password: str = field(repr=False)
    sender: str = field(repr=False)
    public_base_url: str

    @classmethod
    def from_env(cls, env=None, *, transport=None):
        env = os.environ if env is None else env
        try:
            owner_id = int(env.get("THEMATIC_EMAIL_PILOT_OWNER_ID", ""))
            recipient = _mailbox(env.get("THEMATIC_EMAIL_PILOT_RECIPIENT", ""))
            sender = _mailbox(transport.sender if transport else env.get("THEMATIC_SMTP_FROM", ""))
            host = transport.host if transport else env.get("THEMATIC_SMTP_HOST", "")
            port = transport.port if transport else int(env.get("THEMATIC_SMTP_PORT", "465"))
            security = transport.security if transport else env.get("THEMATIC_SMTP_SECURITY", "ssl").lower()
            username = transport.username if transport else env.get("THEMATIC_SMTP_USERNAME", "")
            password = transport.password if transport else env.get("THEMATIC_SMTP_PASSWORD", "")
            base = env.get("PUBLIC_BASE_URL", "https://genealogiya-i-cerkov.ru").rstrip("/")
            origin = urlsplit(base)
            if (owner_id < 1 or not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", host)
                    or not 1 <= port <= 65535 or security not in {"ssl", "starttls"}
                    or not username or not password or origin.scheme != "https"
                    or not origin.hostname or origin.username or origin.password
                    or origin.path or origin.query or origin.fragment
                    or any(c.isspace() or ord(c) < 32 for c in base)):
                raise ValueError
            # Force validation of the port, if specified.
            _ = origin.port
        except (ValueError, TypeError):
            raise ValueError("Invalid pilot mail configuration") from None
        return cls(owner_id, recipient, host, port, security, username, password, sender, base)

    def recipient_allowed(self, user):
        return bool(user and user.id == self.owner_id and user.email == self.recipient)

    def message(self, *, recipient, title, article_slug, delivery_id):
        if recipient != self.recipient:
            raise ValueError("Pilot recipient not allowed")
        message = EmailMessage()
        message["From"] = self.sender
        message["To"] = self.recipient
        message["Subject"] = "Новый тематический материал"
        message["Date"] = formatdate(usegmt=True)
        # Stable for manual reconciliation; SMTP itself does not deduplicate.
        message["Message-ID"] = f"<thematic-{int(delivery_id)}@{urlsplit(self.public_base_url).hostname}>"
        link = self.public_base_url + "/article/" + quote(article_slug, safe="")
        message.set_content(
            "Новый материал по вашей тематической подписке:\n"
            f"{title}\n{link}\n\n"
            "Отключить тематические письма можно в личном кабинете:\n"
            f"{self.public_base_url}/researcher/\n"
        )
        return message


def _response_outcome(code):
    if 400 <= code < 500:
        return SMTPOutcome.REJECTED_TRANSIENT
    if 500 <= code < 600:
        return SMTPOutcome.REJECTED_PERMANENT
    return SMTPOutcome.UNKNOWN


def send_pilot_mail(config, *, recipient, title, article_slug, delivery_id,
                    smtp_ssl=None, smtp=None):
    message = config.message(recipient=recipient, title=title,
                             article_slug=article_slug, delivery_id=delivery_id)
    return send_authenticated_mail(config, recipient=recipient, message=message,
                                   smtp_ssl=smtp_ssl, smtp=smtp)


def send_authenticated_mail(config, *, recipient, message, smtp_ssl=None, smtp=None, tls_context=None):
    """Existing TLS-only transport shared by the controlled pilot and system test.

    Positive DATA => relay acceptance, not delivery. No automatic retries;
    failure responses and exceptions may contain credentials, never log them.
    """
    if config.security not in {'ssl', 'starttls'}:
        return SMTPOutcome.REJECTED_PERMANENT
    recipient = _mailbox(recipient)
    context = tls_context or ssl.create_default_context()
    smtp_ssl = smtp_ssl or smtplib.SMTP_SSL
    smtp = smtp or smtplib.SMTP
    client = None
    try:
        if config.security == "ssl":
            client = smtp_ssl(config.host, config.port, timeout=SMTP_TIMEOUT_SECONDS, context=context)
        else:
            client = smtp(config.host, config.port, timeout=SMTP_TIMEOUT_SECONDS)
            client.ehlo()
            client.starttls(context=context)
            client.ehlo()
        client.login(config.username, config.password)
        refused = client.send_message(message, from_addr=config.sender, to_addrs=[recipient])
        # send_message returns the refused recipient mapping; there is exactly one recipient.
        return SMTPOutcome.ACCEPTED if not refused else SMTPOutcome.UNKNOWN
    except smtplib.SMTPRecipientsRefused as exc:
        # A single recipient; explicit refusal from the relay.
        codes = [item[0] for item in exc.recipients.values()]
        return _response_outcome(codes[0]) if len(codes) == 1 else SMTPOutcome.UNKNOWN
    except smtplib.SMTPResponseException as exc:
        return _response_outcome(exc.smtp_code)
    except smtplib.SMTPNotSupportedError:
        return SMTPOutcome.REJECTED_PERMANENT
    except (OSError, smtplib.SMTPException):
        return SMTPOutcome.UNKNOWN
    finally:
        if client is not None:
            # Do not let a failed QUIT/close erase an already received DATA ACK.
            try:
                client.close()
            except (OSError, smtplib.SMTPException):
                pass
