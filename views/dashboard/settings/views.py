import os
import shutil
from threading import Thread

from flask import jsonify, render_template
from flask.views import MethodView

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article

from utils.search import add_article_to_index

# Глобальная переменная для отслеживания прогресса
reindex_progress = {
    'total': 0,
    'current': 0,
    'status': 'idle',  # idle, running, done, error
    'log': []
}

class ReindexView(MethodView):
    @login_required
    def get(self, current_user):
        return render_template(
            'admin/settings/reindex.html',
            current_user=current_user,
            progress=reindex_progress
        )
    
    @login_required
    @get_session
    def post(self, current_user, db_session):
        global reindex_progress
        
        reindex_progress = {
            'total': 0,
            'current': 0,
            'status': 'running',
            'log': ['Запущена переиндексация...']
        }

        thread = Thread(target=self.reindex_task, kwargs={'db_session': db_session})
        thread.daemon = True
        thread.start()

        return jsonify({'status': 'started'})
    
    def reindex_task(self, db_session):
        try:
            # Получаем все опубликованные статьи
            articles = Article.get_all(db_session)

            reindex_progress['total'] = len(articles)
            reindex_progress['log'].append(f'Найдено статей: {len(articles)}')
            
            # Удаляем старый индекс
            if os.path.exists('search/index'):
                shutil.rmtree('search/index')
                reindex_progress['log'].append('Старый индекс удалён')

            for i, article in enumerate(articles):
                add_article_to_index(article)
                reindex_progress['current'] = i + 1
                if (i + 1) % 10 == 0 or i == len(articles) - 1:
                    reindex_progress['log'].append(f'Индексировано: {i + 1}/{len(articles)}')

            reindex_progress['status'] = 'done'
            reindex_progress['log'].append('Переиндексация завершена!')

        except Exception as e:
            reindex_progress['status'] = 'error'
            reindex_progress['log'].append(f'Ошибка: {str(e)}')

# API для получения прогресса
class ReindexProgressView(MethodView):
    @login_required
    def get(self, current_user):
        return jsonify(reindex_progress)
    
class DashboardDebugDB(MethodView):
    @login_required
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

        


        
