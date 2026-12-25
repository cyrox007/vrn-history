from flask import abort, render_template, request, url_for
from flask.views import MethodView
from components.decorators.db import get_session
from components.models.dictionary import KINDS
from services.dictionary import public_page,public_entry
from services.public_content import get_public_category_tree
from utils.seo import public_url_for


class DictionaryCatalog(MethodView):
    @get_session
    def get(self,db_session):
        q=request.args.get('q','').strip()[:100];kind=request.args.get('kind','');page=request.args.get('page',1,type=int)
        if page<1 or page>10000:abort(404)
        rows,pages=public_page(db_session,q,kind,page)
        if page>max(1,pages):abort(404)
        canonical=public_url_for('public.dictionary_catalog',**({'page':page} if page>1 and not (q or kind) else {}))
        return render_template('public/dictionary/catalog.html',rows=rows,q=q,kind=kind,kinds=KINDS,page=page,pages=pages,
            data={'pages':pages,'page':page},page_url=lambda n:url_for('public.dictionary_catalog',q=q,kind=kind,page=n),
            canonical_url=canonical,noindex=bool(q or kind),nav_categories=get_public_category_tree(db_session))


class DictionaryDetail(MethodView):
    @get_session
    def get(self,db_session,entry_id):
        row=public_entry(db_session,entry_id)
        if row is None:abort(404)
        entry,citation,article,source=row
        return render_template('public/dictionary/detail.html',entry=entry,citation=citation,article=article,source=source,kinds=KINDS,
            data={'pages':1,'page':1},canonical_url=public_url_for('public.dictionary_detail',entry_id=entry.id),nav_categories=get_public_category_tree(db_session))


def install(app):
    app.add_url_rule('/dictionary/',view_func=DictionaryCatalog.as_view('public.dictionary_catalog'))
    app.add_url_rule('/dictionary/<int:entry_id>/',view_func=DictionaryDetail.as_view('public.dictionary_detail'))
