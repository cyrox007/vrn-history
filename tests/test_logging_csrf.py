import logging
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask

from utils.csrf import generate_csrf_token, validate_csrf_token
from utils import celery_logger, logger as app_logger


class CsrfUtilityTests(unittest.TestCase):
    def test_generated_tokens_are_random_hex_and_validate_constant_time(self):
        first = generate_csrf_token()
        second = generate_csrf_token()
        self.assertEqual(len(first), 64)
        self.assertNotEqual(first, second)
        int(first, 16)
        self.assertTrue(validate_csrf_token(first, first))
        self.assertFalse(validate_csrf_token(first, second))
        self.assertFalse(validate_csrf_token("", first))
        self.assertFalse(validate_csrf_token(first, None))


class LoggerTests(unittest.TestCase):
    def test_celery_logger_configures_only_once(self):
        fake_handler = MagicMock(spec=logging.Handler)
        with patch("utils.celery_logger.RotatingFileHandler", return_value=fake_handler):
            log = logging.getLogger("tests.celery.coverage")
            log.handlers.clear()
            first = celery_logger.get_celery_logger(log.name)
            second = celery_logger.get_celery_logger(log.name)

        self.assertIs(first, second)
        self.assertEqual(first.level, logging.INFO)
        self.assertFalse(first.propagate)
        self.assertEqual(first.handlers.count(fake_handler), 1)
        first.handlers.clear()

    def test_app_logger_registers_request_and_response_hooks(self):
        app = Flask(__name__)
        app.config["TESTING"] = True
        app.add_url_rule("/ping", view_func=lambda: "pong", methods=["GET", "POST"])
        fake_file = MagicMock(spec=logging.Handler)
        fake_console = MagicMock(spec=logging.Handler)
        with patch("utils.logger.RotatingFileHandler", return_value=fake_file), patch(
            "utils.logger.logging.StreamHandler", return_value=fake_console
        ):
            returned = app_logger.setup_logger(app)

        self.assertIs(returned, app)
        self.assertIn(fake_file, app.logger.handlers)
        self.assertIn(fake_console, app.logger.handlers)
        self.assertEqual(len(app.before_request_funcs[None]), 1)
        self.assertEqual(len(app.after_request_funcs[None]), 1)

        with patch.object(app.logger, "debug") as debug:
            response = app.test_client().post("/ping", data="payload", content_type="text/plain")
        self.assertEqual(response.status_code, 200)
        messages = [call.args[0] for call in debug.call_args_list]
        self.assertTrue(any("Запрос: POST" in message for message in messages))
        self.assertTrue(any("Body: payload" in message for message in messages))
        self.assertTrue(any("Ответ: 200 OK" in message for message in messages))

        app.logger.removeHandler(fake_file)
        app.logger.removeHandler(fake_console)

    def test_optional_debug_logger_does_not_record_admin_identity_and_password_values(self):
        app = Flask(__name__)
        app.config["TESTING"] = True
        for index, endpoint in enumerate(("admin.user_create", "admin.user_account",
                                         "admin.user_change_password", "admin.user_identity_check",
                                         "admin.user_identity_check_edit")):
            app.add_url_rule(f"/synthetic/{index}", endpoint=endpoint, view_func=lambda: "ok", methods=["POST"])
        fake_file = MagicMock(spec=logging.Handler)
        fake_console = MagicMock(spec=logging.Handler)
        with patch("utils.logger.RotatingFileHandler", return_value=fake_file), patch(
            "utils.logger.logging.StreamHandler", return_value=fake_console
        ):
            app_logger.setup_logger(app)
        with patch.object(app.logger, "debug") as debug:
            for index in range(5):
                self.assertEqual(app.test_client().post(
                    f"/synthetic/{index}?value=synthetic-secret-query",
                    json={"password": "synthetic-secret-password", "value": "synthetic-identity-value"},
                    headers={"X-CSRFToken": "synthetic-secret-csrf"},
                ).status_code, 200)
            messages = repr(debug.call_args_list)
        for marker in ("synthetic-secret-query", "synthetic-secret-password",
                       "synthetic-identity-value", "synthetic-secret-csrf"):
            self.assertNotIn(marker, messages)
        app.logger.removeHandler(fake_file)
        app.logger.removeHandler(fake_console)


if __name__ == "__main__":
    unittest.main()
