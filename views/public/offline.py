"""Explicit public offline text snapshots; no admin or scientific private data."""
from datetime import datetime, timezone
import re
from bs4 import BeautifulSoup
from flask import jsonify, render_template, send_from_directory, request, current_app, url_for
from flask.views import MethodView
from sqlalchemy import select, func
from components.decorators.db import get_session
from components.models import Article

MAX_BYTES=1024*1024
TTL_MS=72*60*60*1000


def reading_text(html):
    soup=BeautifulSoup(html or '', 'html.parser')
    # Exclude active content, widgets/scripts and explicitly hidden text.
    for node in soup.select('script,style,noscript,iframe,object,embed,form,svg,template,[hidden],[aria-hidden="true"]'):
        if node.parent is not None:node.decompose()
    for node in soup.find_all(style=True):
        if node.parent is not None and re.search(r'display\s*:\s*none|visibility\s*:\s*hidden',node.get('style',''),re.I):node.decompose()
    for node in soup.find_all('br'):node.replace_with('\n')
    for node in soup.find_all(['p','h1','h2','h3','h4','h5','li','blockquote','tr','pre','div','section','figcaption']):
        if node.parent is not None:node.append('\n\n')
    return '\n\n'.join(' '.join(line.split()) for line in soup.get_text().splitlines() if line.strip())


class OfflineSnapshot(MethodView):
    @get_session
    def get(self,db_session,article_slug):
        if not 1<=len(article_slug)<=255 or request.args:return jsonify(error='Недопустимый адрес'),400
        # Query only the currently published article body and public link.
        # Never instantiate a user, revision, archive page or private ORM bundle.
        row=db_session.execute(select(Article.slug,Article.title,
            func.substr(Article.content,1,MAX_BYTES+1).label('content'))
            .where(Article.slug==article_slug,Article.status=='published')).one_or_none()
        if row is None:return jsonify(error='Материал недоступен'),404
        content=row.content or ''
        if len(content.encode())>MAX_BYTES:return jsonify(error='Материал слишком велик для офлайн-чтения'),413
        text=reading_text(content)
        if not text:return jsonify(error='Нет текста для офлайн-чтения'),422
        now=int(datetime.now(timezone.utc).timestamp()*1000)
        response=jsonify(schema='vrn-public-text-v1',slug=row.slug,title=row.title,text=text,url=url_for('public.article_detail',article_slug=row.slug),issued_at=now,expires_at=now+TTL_MS)
        response.headers['X-Offline-Public-Snapshot']='v1'
        return response


def install(app):
    @app.get('/offline/',endpoint='public.offline_reader')
    def reader():return render_template('public/offline/index.html')
    @app.get('/offline/sw.js',endpoint='public.offline_worker')
    def worker():
        response=send_from_directory(current_app.static_folder,'js/offline-worker.js',mimetype='application/javascript')
        response.headers['Service-Worker-Allowed']='/'
        return response
    app.add_url_rule('/offline/v1/articles/<article_slug>',view_func=OfflineSnapshot.as_view('public.offline_snapshot'))
    @app.after_request
    def offline_security(response):
        if (request.endpoint or '').startswith('public.offline_'):
            response.headers['Cache-Control']='no-store'
            response.headers['X-Robots-Tag']='noindex, nofollow'
            response.headers['Referrer-Policy']='no-referrer'
            if request.endpoint=='public.offline_reader':
                response.headers['Content-Security-Policy']="default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'"
        return response
