import functools
import logging

from flask import current_app, flash
from werkzeug.exceptions import HTTPException, InternalServerError

from database import db_session


logger = logging.getLogger(__name__)


def get_session(func):
    @functools.wraps(func)
    def _wrapper(self, *args, **kwargs):
        session_kwargs = kwargs.copy()
        session_kwargs['db_session'] = db_session

        try:
            return func(self, *args, **session_kwargs)
        except HTTPException:
            # abort(404/403/...) is Flask control flow, not a database failure.
            # Let Flask's normal error handlers keep the intended HTTP status.
            raise
        except Exception as e:
            db_session.rollback()

            # В режиме отладки пробрасываем исключение дальше.
            if current_app.debug:
                raise

            # В боевом режиме — логируем и показываем InternalServerError.
            logger.exception("Ошибка базы данных: %s", str(e))
            flash("Произошла внутренняя ошибка сервера.", 'error')
            raise InternalServerError("Внутренняя ошибка сервера") from e
        finally:
            db_session.close()
    return _wrapper
