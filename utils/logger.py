import logging
import os
from logging.handlers import RotatingFileHandler
from flask import request

from setting import config

# Создаем папку logs, если её нет
LOG_DIR = os.path.join(config.BASE_DIR, "static", ".logs")
os.makedirs(LOG_DIR, exist_ok=True)

def setup_logger(app):
    # Уровень логирования
    # app.logger.setLevel(logging.DEBUG)

    # Формат сообщений
    formatter = logging.Formatter(
        '[%(asctime)s] %(levelname)s in %(module)s: %(message)s'
    )

    # Логирование в файл
    file_handler = RotatingFileHandler(
        os.path.join(LOG_DIR, 'app.log'),
        maxBytes=1024 * 1024 * 5,  # 5 MB
        backupCount=5
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(logging.INFO)

    # Логирование в консоль
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.setLevel(logging.DEBUG)

    # Добавляем хендлеры
    app.logger.addHandler(file_handler)
    app.logger.addHandler(console_handler)

    @app.before_request
    def log_request_info():
        # Не журналируем значения учётных данных, CSRF, cookie и параметры
        # предварительной проверки даже при явно включённом debug-логгере.
        if request.endpoint in {
            "auth.login", "auth.register", "auth.change_password",
            "admin.user_create", "admin.user_account", "admin.user_change_password",
            "admin.user_identity_check", "admin.user_identity_check_edit",
        }:
            app.logger.debug("Запрос: %s %s (учётные данные скрыты)", request.method, request.path)
            return
        app.logger.debug(f"Запрос: {request.method} {request.url}")
        app.logger.debug(f"Headers: {dict(request.headers)}")
        if request.method == "POST" or request.method == "PUT":
            app.logger.debug(f"Body: {request.get_data(as_text=True)}")

    @app.after_request
    def log_response_info(response):
        app.logger.debug(f"Ответ: {response.status}")
        return response

    return app