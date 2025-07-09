import functools
from flask import flash
from werkzeug.exceptions import InternalServerError
from database import db_session


def get_session(func):
    @functools.wraps(func)
    def _wrapper(self, *args, **kwargs):  # self — первый аргумент
        session_kwargs = kwargs.copy()
        session_kwargs['db_session'] = db_session

        try:
            return func(self, *args, **session_kwargs)  # Передаем db_session
        except Exception as e:
            db_session.rollback()
            flash(f"Ошибка базы данных: {str(e)}", 'error')
            # Лучше логировать, чем просто закрывать
            raise InternalServerError(f"Внутренняя ошибка сервера: {str(e)}")
        finally:
            db_session.close()
    return _wrapper
