import functools
import logging
from flask import flash, current_app, has_request_context
from werkzeug.exceptions import InternalServerError
from database import db_session


# Настройка логгера
logger = logging.getLogger(__name__)


def get_session(func):
    @functools.wraps(func)
    def _wrapper(self, *args, **kwargs):
        session_kwargs = kwargs.copy()
        session_kwargs['db_session'] = db_session

        try:
            return func(self, *args, **session_kwargs)
        except Exception as e:
            # В режиме отладки пробрасываем исключение дальше
            if current_app.debug:
                db_session.rollback()
                raise  # Проброс ошибки для Flask Debugger'а

            # В боевом режиме — логируем и показываем InternalServerError
            db_session.rollback()
            logger.exception("Ошибка базы данных: %s", str(e))
            flash("Произошла внутренняя ошибка сервера.", 'error')
            raise InternalServerError("Внутренняя ошибка сервера") from e
        finally:
            db_session.close()
    return _wrapper