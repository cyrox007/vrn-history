# utils/celery_logger.py
import logging
import os
from logging.handlers import RotatingFileHandler
from setting import config

LOG_DIR = os.path.join(config.BASE_DIR, "static", ".logs")
os.makedirs(LOG_DIR, exist_ok=True)

def get_celery_logger(name):
    logger = logging.getLogger(name)
    if not logger.handlers:  # избегаем дублирования хендлеров
        logger.setLevel(logging.INFO)
        formatter = logging.Formatter(
            '[%(asctime)s] %(levelname)s in %(name)s:%(funcName)s:%(lineno)d — %(message)s'
        )
        file_handler = RotatingFileHandler(
            os.path.join(LOG_DIR, 'celery.log'),
            maxBytes=5 * 1024 * 1024,
            backupCount=3
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        logger.propagate = False  # не дублировать в root
    return logger