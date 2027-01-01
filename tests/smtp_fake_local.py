"""Local-only TLS SMTP stand-in; synthetic addresses, no external traffic."""
from contextlib import contextmanager
from pathlib import Path
from socketserver import ThreadingTCPServer, StreamRequestHandler
from tempfile import TemporaryDirectory
from threading import Thread
import ssl
import subprocess

HOST = 'smtp.example.test'


@contextmanager
def fake_tls_smtp():
    with TemporaryDirectory() as folder:
        cert, key = Path(folder)/'certificate.pem', Path(folder)/'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                        '-subj', f'/CN={HOST}', '-addext', f'subjectAltName=DNS:{HOST}',
                        '-days', '1', '-keyout', str(key), '-out', str(cert)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        client_context = ssl.create_default_context(cafile=str(cert))
        received, authentication, server_names = [], [], []
        context.set_servername_callback(lambda sock, name, ctx: server_names.append(name))

        class Handler(StreamRequestHandler):
            def reply(self, text):
                self.wfile.write(text + b'\r\n'); self.wfile.flush()

            def handle(self):
                sender, recipients = None, []
                self.reply(b'220 fixture ESMTP ready')
                while True:
                    line = self.rfile.readline(65536)
                    if not line:
                        break
                    command = line.strip()
                    upper = command.upper()
                    if upper.startswith((b'EHLO ', b'HELO ')):
                        self.reply(b'250-fixture'); self.reply(b'250 AUTH PLAIN')
                    elif upper.startswith(b'AUTH PLAIN '):
                        authentication.append(command.split(b' ', 2)[2]); self.reply(b'235 authenticated')
                    elif upper.startswith(b'MAIL FROM:'):
                        sender = command[10:]; recipients = []; self.reply(b'250 sender ok')
                    elif upper.startswith(b'RCPT TO:'):
                        recipients.append(command[8:]); self.reply(b'250 recipient ok')
                    elif upper == b'DATA':
                        self.reply(b'354 end with dot')
                        data = []
                        while True:
                            line = self.rfile.readline(65536)
                            if not line or line == b'.\r\n':
                                break
                            data.append(line)
                        received.append((sender, tuple(recipients), b''.join(data)))
                        self.reply(b'250 accepted')
                    elif upper == b'QUIT':
                        self.reply(b'221 bye'); break
                    else:
                        self.reply(b'500 unsupported')

        class Server(ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

            def get_request(self):
                sock, addr = super().get_request()
                try:
                    return context.wrap_socket(sock, server_side=True), addr
                except Exception:
                    sock.close(); raise

        with Server(('127.0.0.1', 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                yield server.server_address[1], client_context, received, authentication, server_names
            finally:
                server.shutdown(); thread.join(timeout=5)
