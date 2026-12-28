"""Offline SMTP adapter tests: no socket or real provider."""
import smtplib
import ssl
import unittest
from unittest.mock import Mock, patch

from services.thematic_smtp import (
    SMTPPilot, SMTPOutcome, pilot_enabled, pilot_schedule_enabled, send_pilot_mail,
)


def pilot_env(owner=2, recipient="editor@example.test"):
    return {
        "THEMATIC_EMAIL_PILOT_ENABLED": "true",
        "THEMATIC_EMAIL_PILOT_OWNER_ID": str(owner),
        "THEMATIC_EMAIL_PILOT_RECIPIENT": recipient,
        "THEMATIC_SMTP_HOST": "smtp.example.test",
        "THEMATIC_SMTP_PORT": "465",
        "THEMATIC_SMTP_SECURITY": "ssl",
        "THEMATIC_SMTP_USERNAME": "synthetic-user",
        "THEMATIC_SMTP_PASSWORD": "synthetic-password",
        "THEMATIC_SMTP_FROM": "sender@example.test",
        "PUBLIC_BASE_URL": "https://example.test",
    }


class SMTPPilotTests(unittest.TestCase):
    def config(self, **overrides):
        return SMTPPilot.from_env({**pilot_env(), **overrides})

    def test_default_off_and_validation(self):
        self.assertFalse(pilot_enabled({}))
        self.assertFalse(pilot_schedule_enabled(pilot_env()))
        self.assertFalse(pilot_schedule_enabled({"THEMATIC_EMAIL_PILOT_SCHEDULE_ENABLED": "true"}))
        self.assertTrue(pilot_schedule_enabled({**pilot_env(), "THEMATIC_EMAIL_PILOT_SCHEDULE_ENABLED": "true"}))
        for overrides in (
            {"THEMATIC_EMAIL_PILOT_OWNER_ID": "0"},
            {"THEMATIC_EMAIL_PILOT_RECIPIENT": "editor@example.test\nBcc: other@example.test"},
            {"THEMATIC_SMTP_SECURITY": "plain"},
            {"THEMATIC_SMTP_PASSWORD": ""},
            {"THEMATIC_SMTP_PORT": "99999"},
            {"PUBLIC_BASE_URL": "http://example.test"},
            {"PUBLIC_BASE_URL": "https://user:password@example.test"},
        ):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, "Invalid pilot mail configuration"):
                self.config(**overrides)
        cfg=self.config()
        self.assertNotIn("synthetic-password", repr(cfg))
        self.assertNotIn("synthetic-user", repr(cfg))
        self.assertNotIn("editor@example.test", repr(cfg))

    def test_tls_only_exact_envelope_and_stable_id(self):
        client=Mock()
        client.send_message.return_value={}
        factory=Mock(return_value=client)
        cfg=self.config()
        with patch("services.thematic_smtp.smtplib.SMTP", side_effect=AssertionError("plaintext SMTP")):
            result=send_pilot_mail(cfg,recipient=cfg.recipient,title="Петров",article_slug="a/b",delivery_id=7,smtp_ssl=factory)
        self.assertIs(SMTPOutcome.ACCEPTED,result)
        self.assertEqual(("smtp.example.test",465),factory.call_args.args)
        self.assertEqual(5,factory.call_args.kwargs["timeout"])
        self.assertTrue(factory.call_args.kwargs["context"].check_hostname)
        self.assertEqual(ssl.CERT_REQUIRED,factory.call_args.kwargs["context"].verify_mode)
        client.login.assert_called_once_with("synthetic-user","synthetic-password")
        message=client.send_message.call_args.args[0]
        self.assertEqual({"from_addr":cfg.sender,"to_addrs":[cfg.recipient]},client.send_message.call_args.kwargs)
        self.assertEqual("<thematic-7@example.test>",str(message["Message-ID"]))
        self.assertEqual(str(message["Message-ID"]),str(cfg.message(recipient=cfg.recipient,title="Петров",article_slug="a/b",delivery_id=7)["Message-ID"]))
        self.assertIn("https://example.test/article/a%2Fb",message.get_content())
        self.assertIn("https://example.test/researcher/",message.get_content())
        client.close.assert_called_once()
        with self.assertRaisesRegex(ValueError,"Pilot recipient not allowed"):
            send_pilot_mail(cfg,recipient="another@example.test",title="not sent",article_slug="a",delivery_id=1,smtp_ssl=factory)
        self.assertEqual(1,factory.call_count)

    def test_starttls_before_credentials_and_no_fallback(self):
        cfg=self.config(THEMATIC_SMTP_SECURITY="starttls",THEMATIC_SMTP_PORT="587")
        client=Mock()
        client.send_message.return_value={}
        factory=Mock(return_value=client)
        result=send_pilot_mail(cfg,recipient=cfg.recipient,title="Петров",article_slug="a",delivery_id=1,smtp=factory)
        self.assertIs(SMTPOutcome.ACCEPTED,result)
        self.assertEqual(["ehlo","starttls","ehlo","login","send_message","close"],[call[0] for call in client.method_calls])
        refused=Mock()
        refused.starttls.side_effect=smtplib.SMTPNotSupportedError("no TLS")
        result=send_pilot_mail(cfg,recipient=cfg.recipient,title="Петров",article_slug="a",delivery_id=1,smtp=Mock(return_value=refused))
        self.assertIs(SMTPOutcome.REJECTED_PERMANENT,result)
        refused.login.assert_not_called()
        refused.send_message.assert_not_called()

    def test_rejections_and_ambiguity_never_repeat(self):
        cfg=self.config()
        for error,expected in (
            (smtplib.SMTPDataError(451,b"temporary"),SMTPOutcome.REJECTED_TRANSIENT),
            (smtplib.SMTPRecipientsRefused({cfg.recipient:(550,b"permanent")}),SMTPOutcome.REJECTED_PERMANENT),
            (TimeoutError("after DATA"),SMTPOutcome.UNKNOWN),
            (smtplib.SMTPServerDisconnected("after DATA"),SMTPOutcome.UNKNOWN),
        ):
            with self.subTest(expected=expected):
                client=Mock()
                client.send_message.side_effect=error
                factory=Mock(return_value=client)
                result=send_pilot_mail(cfg,recipient=cfg.recipient,title="Петров",article_slug="a",delivery_id=1,smtp_ssl=factory)
                self.assertIs(expected,result)
                self.assertEqual(1,factory.call_count)
                client.send_message.assert_called_once()
                client.close.assert_called_once()
        client=Mock()
        client.send_message.return_value={}
        client.close.side_effect=OSError("close failed")
        self.assertIs(SMTPOutcome.ACCEPTED,send_pilot_mail(cfg,recipient=cfg.recipient,title="Петров",article_slug="a",delivery_id=1,smtp_ssl=Mock(return_value=client)))
