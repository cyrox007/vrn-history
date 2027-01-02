"""Administrator-managed SMTP settings; credentials and egress policy stay in runtime.

No network on settings reads/saves. Connections resolve the approved hostname
once, reject every non-public address and connect to a pinned numeric address
while retaining the original hostname for certificate verification/SNI.
"""
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
import ipaddress
import os
import re
import smtplib
import socket

from services.thematic_smtp import SMTPOutcome, _mailbox, send_authenticated_mail

_TLS_PORTS = {'ssl': 465, 'starttls': 587}
_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', re.ASCII)
# Do not route SMTP through IPv6 mechanisms that can embed IPv4 destinations.
_NAT64 = tuple(ipaddress.ip_network(value) for value in ('64:ff9b::/96','64:ff9b:1::/48'))


class MailConfigError(ValueError):
    """Fixed safe configuration failure; never embed supplied values."""


def admin_mode_enabled(env=None):
    env = os.environ if env is None else env
    return env.get('SYSTEM_SMTP_ADMIN_ENABLED', '').lower() == 'true'


def validate_host(raw):
    host = raw.strip().lower()
    if not host or len(host) > 253 or not host.isascii() or '.' not in host:
        raise MailConfigError('Укажите DNS-имя SMTP-сервера без URL, порта или IP-адреса.')
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise MailConfigError('Укажите DNS-имя SMTP-сервера без URL, порта или IP-адреса.')
    if (not all(_LABEL.fullmatch(label) for label in host.split('.')) or host.split('.')[-1].isdigit()
            or host.endswith(('.localhost', '.local'))):
        raise MailConfigError('Укажите DNS-имя SMTP-сервера без URL, порта или IP-адреса.')
    return host


def validate_values(*, enabled, host, port, security, sender):
    if not all(isinstance(value, str) for value in (host, security, sender)):
        raise MailConfigError('Некорректные поля системной почты.')
    try:
        if type(enabled) is not bool or not re.fullmatch(r'[0-9]{1,5}', str(port)):
            raise ValueError
        port = int(port)
    except (ValueError, TypeError):
        raise MailConfigError('Некорректный SMTP-порт.') from None
    if _TLS_PORTS.get(security) != port:
        raise MailConfigError('Допустимы только TLS: SSL/TLS — 465, STARTTLS — 587.')
    host = validate_host(host) if host.strip() else ''
    sender = sender.strip()
    if sender:
        try:
            if len(sender) > 254:
                raise ValueError
            sender = _mailbox(sender)
        except ValueError:
            raise MailConfigError('Укажите один корректный адрес отправителя без имени или списка.') from None
    if enabled and (not host or not sender):
        raise MailConfigError('Для включения заполните сервер и адрес отправителя.')
    return dict(enabled=enabled, host=host, port=port, security=security, sender=sender)


def approved_endpoints(env=None):
    env = os.environ if env is None else env
    raw = env.get('SYSTEM_SMTP_ALLOWED_ENDPOINTS', '')
    if not raw or len(raw) > 4096:
        return frozenset()
    endpoints = set()
    try:
        for entry in raw.split(','):
            host, port, security = entry.strip().split(':')
            value = validate_values(enabled=False, host=host, port=port, security=security, sender='')
            if not value['host']:
                raise ValueError
            endpoints.add((value['host'], value['port'], value['security']))
    except (ValueError, TypeError):
        return frozenset()  # malformed runtime policy fails closed, not partially accepted
    return frozenset(endpoints)


def _credentials(env):
    username = env.get('SYSTEM_SMTP_USERNAME', '')
    password = env.get('SYSTEM_SMTP_PASSWORD', '')
    for value, limit in ((username, 512), (password, 4096)):
        if not value or len(value) > limit or not value.isascii() or any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise MailConfigError('Учётные данные SMTP не заданы в защищённом окружении.')
    return username, password


@dataclass(frozen=True)
class SystemSMTP:
    host: str
    port: int
    security: str
    sender: str = field(repr=False)
    username: str = field(repr=False)
    password: str = field(repr=False)


def active_config(values, env=None):
    env = os.environ if env is None else env
    if not admin_mode_enabled(env):
        raise MailConfigError('Оператор не разрешил управляемую системную почту.')
    fields = validate_values(**values)
    if not fields['enabled']:
        raise MailConfigError('Системная почта выключена.')
    endpoint = (fields['host'], fields['port'], fields['security'])
    if endpoint not in approved_endpoints(env):
        raise MailConfigError('Этот SMTP-сервер и режим не разрешены оператором.')
    username, password = _credentials(env)
    return SystemSMTP(*endpoint, fields['sender'], username, password)


def row_values(row):
    return {name: getattr(row, name) for name in ('enabled', 'host', 'port', 'security', 'sender')}


def test_recipient(user_email, env=None):
    env = os.environ if env is None else env
    try:
        recipient = _mailbox(env.get('SYSTEM_SMTP_TEST_RECIPIENT', ''))
    except ValueError:
        raise MailConfigError('Контрольный получатель не задан оператором.') from None
    if recipient != user_email:
        raise MailConfigError('Тест разрешён только администратору с согласованным адресом.')
    return recipient


def runtime_status(user_email, env=None):
    env = os.environ if env is None else env
    try:
        _credentials(env); credentials = True
    except MailConfigError:
        credentials = False
    try:
        test_recipient(user_email, env); test_allowed = True
    except MailConfigError:
        test_allowed = False
    return dict(mode=admin_mode_enabled(env), credentials=credentials,
                endpoints=bool(approved_endpoints(env)), test_allowed=test_allowed)


def resolve_public_address(host, port, *, resolver=None):
    """All answers must be global unicast; no DNS rebinding or private fallback."""
    resolver = resolver or socket.getaddrinfo
    try:
        answers = resolver(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        addresses = []
        for family, _, _, _, sockaddr in answers:
            if family not in (socket.AF_INET, socket.AF_INET6) or '%' in sockaddr[0]:
                raise ValueError
            address = ipaddress.ip_address(sockaddr[0])
            if (not address.is_global or address.is_multicast or address.is_reserved
                    or address.is_loopback or address.is_link_local or address.is_unspecified
                    or getattr(address, 'ipv4_mapped', None) is not None
                    or getattr(address, 'sixtofour', None) is not None
                    or getattr(address, 'teredo', None) is not None
                    or (address.version == 6 and any(address in network for network in _NAT64))):
                raise ValueError
            addresses.append(str(address))
        if not addresses:
            raise ValueError
    except (ValueError, TypeError, OSError, IndexError):
        raise MailConfigError('SMTP-адрес недоступен или относится к запрещённой сети.') from None
    return addresses[0]  # one attempt, never retry another address


def pinned_factories(address):
    """Transport internals; callers must first pass resolve_public_address.

    SMTP._host remains the approved DNS name for STARTTLS; SSL uses that same
    DNS name explicitly. The socket connects to the already pinned IP, not a
    second DNS resolution of the original host.
    """
    class PinnedSMTP(smtplib.SMTP):
        def _get_socket(self, host, port, timeout):
            return socket.create_connection((address, port), timeout, self.source_address)

    class PinnedSSL(smtplib.SMTP_SSL):
        def _get_socket(self, host, port, timeout):
            sock = socket.create_connection((address, port), timeout, self.source_address)
            try:
                return self.context.wrap_socket(sock, server_hostname=host)
            except BaseException:
                sock.close()
                raise

    return PinnedSSL, PinnedSMTP


def transport_factories(config):
    return pinned_factories(resolve_public_address(config.host, config.port))


def send_test_mail(config, recipient):
    """One explicit controlled test; caller authorizes fixed runtime recipient."""
    try:
        smtp_ssl, smtp = transport_factories(config)
    except MailConfigError:
        return SMTPOutcome.UNKNOWN
    message = EmailMessage()
    message['From'] = config.sender
    message['To'] = recipient
    message['Subject'] = 'Проверка системной почты'
    message['Date'] = formatdate(usegmt=True)
    message['Message-ID'] = make_msgid(domain='genealogiya-i-cerkov.ru')
    message.set_content('Это контрольное письмо системной почты. Никаких данных научного архива или подписок не передано.')
    return send_authenticated_mail(config, recipient=recipient, message=message, smtp_ssl=smtp_ssl, smtp=smtp)
