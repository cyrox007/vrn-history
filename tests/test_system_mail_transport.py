"""No provider traffic: actual local TLS plus SSRF policy regression."""
from email.message import EmailMessage
import base64
import socket
import unittest
from unittest.mock import Mock, patch

from services.system_mail import (MailConfigError, SystemSMTP, active_config, approved_endpoints,
                                  pinned_factories, resolve_public_address, runtime_status, validate_values)
from services.thematic_smtp import SMTPOutcome, send_authenticated_mail
from smtp_fake_local import HOST, fake_tls_smtp


def system_env(**overrides):
    return {**{
        'SYSTEM_SMTP_ADMIN_ENABLED': 'true', 'SYSTEM_SMTP_ALLOWED_ENDPOINTS': f'{HOST}:465:ssl',
        'SYSTEM_SMTP_USERNAME': 'synthetic-mail-user', 'SYSTEM_SMTP_PASSWORD': 'synthetic-mail-password',
        'SYSTEM_SMTP_TEST_RECIPIENT': 'admin@example.test',
    }, **overrides}


def system_values(**overrides):
    return {**dict(enabled=True, host=HOST, port=465, security='ssl', sender='sender@example.test'), **overrides}


class SystemMailTransportTests(unittest.TestCase):
    def test_strict_settings_and_runtime_gate(self):
        cfg = active_config(system_values(), system_env())
        self.assertFalse('synthetic-mail-password' in repr(cfg))
        self.assertFalse('synthetic-mail-user' in repr(cfg))
        for host in ('127.0.0.1', '127.1', '::1', 'localhost', 'foo.local', 'https://smtp.example.test',
                     'smtp.example.test:465', 'smtp.example.test@private.test', 'bad..test', 'bad.test/abc'):
            with self.subTest(host=host), self.assertRaises(MailConfigError):
                validate_values(**system_values(host=host))
        for values in (system_values(port=25), system_values(security='plain'), system_values(port=587),
                       system_values(sender='sender@example.test\r\nBCC: other@example.test'), system_values(host='')):
            with self.assertRaises(MailConfigError):validate_values(**values)
        for env in ({}, system_env(SYSTEM_SMTP_ADMIN_ENABLED='false'), system_env(SYSTEM_SMTP_PASSWORD=''),
                    system_env(SYSTEM_SMTP_ALLOWED_ENDPOINTS='wrong.example.test:465:ssl'),
                    system_env(SYSTEM_SMTP_ALLOWED_ENDPOINTS=f'{HOST}:465:ssl,bad')):
            with self.assertRaises(MailConfigError):active_config(system_values(),env)
        self.assertEqual(approved_endpoints(system_env(SYSTEM_SMTP_ALLOWED_ENDPOINTS=f'{HOST}:465:ssl,bad')),frozenset())
        status = runtime_status('admin@example.test',system_env())
        self.assertEqual(status,dict(mode=True,credentials=True,endpoints=True,test_allowed=True))
        self.assertFalse(runtime_status('other@example.test',system_env())['test_allowed'])
        self.assertNotIn('synthetic-mail-password',repr(status))

    def test_dns_rejects_mixed_private_and_special_addresses_before_socket(self):
        def answer(address):
            return (socket.AF_INET6 if ':' in address else socket.AF_INET, socket.SOCK_STREAM,
                    socket.IPPROTO_TCP, '', (address, 465))
        for bad in ('127.0.0.1','10.0.0.1','169.254.169.254','192.168.1.1','224.0.0.1','0.0.0.0',
                    '::1','fe80::1','fc00::1','::ffff:93.184.216.34','ff02::1',
                    '64:ff9b::7f00:1','2002:7f00:1::','2001::1'):
            with self.subTest(bad=bad), self.assertRaises(MailConfigError):
                resolve_public_address(HOST,465,resolver=Mock(return_value=[answer('93.184.216.34'),answer(bad)]))
        with self.assertRaises(MailConfigError):
            resolve_public_address(HOST,465,resolver=Mock(side_effect=OSError('synthetic DNS error')))
        resolver=Mock(return_value=[answer('93.184.216.34')])
        self.assertEqual(resolve_public_address(HOST,465,resolver=resolver),'93.184.216.34')
        resolver.assert_called_once()

    def test_actual_tls_socket_pinned_host_certificate_auth_single_recipient(self):
        with fake_tls_smtp() as (port, context, received, authentication, names):
            cfg=SystemSMTP(HOST,port,'ssl','sender@example.test','synthetic-mail-user','synthetic-mail-password')
            message=EmailMessage();message['From']=cfg.sender;message['To']='admin@example.test';message['Subject']='Synthetic test';message.set_content('Synthetic local content')
            # Loopback is forbidden by the production resolver; exercise the
            # internal socket factory directly against this synthetic TLS server.
            ssl_factory,smtp_factory=pinned_factories('127.0.0.1')
            result=send_authenticated_mail(cfg,recipient='admin@example.test',message=message,
                                           smtp_ssl=ssl_factory,smtp=smtp_factory,tls_context=context)
            self.assertIs(result,SMTPOutcome.ACCEPTED)
            self.assertEqual(names,[HOST])
            self.assertTrue(context.check_hostname)
            self.assertEqual(authentication,[base64.b64encode(b'\0synthetic-mail-user\0synthetic-mail-password')])
            self.assertEqual(len(received),1)
            self.assertEqual(received[0][1],(b'<admin@example.test>',))
            self.assertIn(b'Synthetic local content',received[0][2])

    def test_starttls_without_tls_never_authenticates(self):
        cfg=active_config(system_values(port=587,security='starttls'),system_env(SYSTEM_SMTP_ALLOWED_ENDPOINTS=f'{HOST}:587:starttls'))
        message=EmailMessage();message.set_content('Synthetic')
        client=Mock();client.starttls.side_effect=__import__('smtplib').SMTPNotSupportedError('fixture no TLS')
        result=send_authenticated_mail(cfg,recipient='admin@example.test',message=message,smtp=Mock(return_value=client))
        self.assertIs(result,SMTPOutcome.REJECTED_PERMANENT);client.login.assert_not_called();client.send_message.assert_not_called()
