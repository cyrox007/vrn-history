from threading import Lock, Thread

from flask import jsonify, render_template
from flask.views import MethodView

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.models.article import Article

from utils.search import rebuild_index

from database import engine, SessionFactory

# Состояние отображается в текущем web-процессе. Блокировка не позволяет
# запустить две перестройки одновременно в одном процессе.
reindex_guard = Lock()

# Глобальная переменная для отслеживания прогресса
reindex_progress = {
    'total': 0,
    'current': 0,
    'status': 'idle',  # idle, running, done, error
    'log': []
}

class ReindexView(MethodView):
    @admin_required
    def get(self, current_user):
        return render_template(
            'admin/settings/reindex.html',
            current_user=current_user,
            progress=reindex_progress
        )
    
    @admin_required
    @get_session
    def post(self, current_user, db_session):
        global reindex_progress

        if not reindex_guard.acquire(blocking=False):
            return jsonify({"status": "already_running"}), 409

        reindex_progress = {
            'total': 0,
            'current': 0,
            'status': 'running',
            'log': ['Запущена переиндексация...']
        }

        try:
            thread = Thread(target=self.reindex_task, daemon=True)
            thread.start()
        except Exception:
            reindex_guard.release()
            raise

        return jsonify({'status': 'started'})
    
    def reindex_task(self):
        # Создаём новую сессию, независимую от Flask
        db_session = SessionFactory()
        try:
            # Получаем только опубликованные статьи
            articles = db_session.query(Article).filter(Article.status == 'published').all()

            reindex_progress['total'] = len(articles)
            reindex_progress['log'].append(f'Найдено статей: {len(articles)}')

            reindex_progress['log'].append('Собирается новый индекс...')
            rebuild_index(db_session, Article)
            reindex_progress['current'] = len(articles)

            reindex_progress['status'] = 'done'
            reindex_progress['log'].append('Переиндексация завершена!')

        except Exception as e:
            reindex_progress['status'] = 'error'
            reindex_progress['log'].append(f'Ошибка: {str(e)}')
        finally:
            db_session.close()
            reindex_guard.release()

# API для получения прогресса
class ReindexProgressView(MethodView):
    @admin_required
    def get(self, current_user):
        return jsonify(reindex_progress)
    
class DashboardDebugDB(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session):
        from sqlalchemy import inspect
        inspector = inspect(db_session.bind)
        pool = db_session.get_bind().pool
        return {
            "checkedout": pool.checkedout(),
            "size": pool.size(),
            "overflow": pool.overflow(),
            "detached": inspector.get_autocommit(),
        }

        


        
