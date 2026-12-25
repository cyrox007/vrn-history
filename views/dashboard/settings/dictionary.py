"""Existing admin shell: source-backed terms and explicit article occurrences."""
from flask import abort, flash, g, redirect, render_template, request, url_for
from flask.views import MethodView
from sqlalchemy.exc import IntegrityError
from components.decorators.auth import admin_required, login_required
from components.decorators.db import get_session
from components.models import DictionaryEntry
from components.models.dictionary import KINDS
from services.dictionary import (admin_page,citation_choices,citation_token,_source_query,public_entry,save_entry,withdraw_entry,
    public_page,occurrence_choices,article_links,confirm_link,withdraw_link)
from components.models import ArticleCitation
from services.historical_access import managed_article


def _page():
    value=request.args.get('page',1,type=int)
    if value<1 or value>10000:abort(404)
    return value


def _notice(exc):
    return str(exc) if isinstance(exc,ValueError) else 'Конфликт данных. Обновите страницу.'


class DictionaryCatalogAdmin(MethodView):
    @admin_required
    @get_session
    def get(self,current_user,db_session):
        q=request.args.get('q','').strip()[:100];kind=request.args.get('kind','');page=_page()
        rows,live,pages=admin_page(db_session,q,kind,page)
        if page>max(1,pages):abort(404)
        return render_template('admin/settings/dictionary_catalog.html',current_user=current_user,rows=rows,live=live,
                               q=q,kind=kind,kinds=KINDS,page=page,pages=pages)


class DictionaryEntryAdmin(MethodView):
    def _render(self,db,actor,entry_id,error=None,draft=None):
        entry=db.get(DictionaryEntry,entry_id) if entry_id else None
        if entry_id and not entry:abort(404)
        q=request.args.get('q','').strip()[:100];after=request.args.get('after',0,type=int)
        citation_id=(draft.get('citation_id',type=int) if draft is not None else
                     request.args.get('citation_id',entry.citation_id if entry else None,type=int))
        citation=db.execute(_source_query().where(ArticleCitation.id==citation_id)).one_or_none() if citation_id else None
        choices,next_after=citation_choices(db,q,after)
        live=bool(entry and public_entry(db,entry.id))
        return render_template('admin/settings/dictionary_entry.html',current_user=actor,entry=entry,kinds=KINDS,live=live,
                               citation=citation,citation_token=citation_token(*citation) if citation else None,choices=choices,next_after=next_after,q=q,draft=draft,error=error)

    @admin_required
    @get_session
    def get(self,current_user,db_session,entry_id=None):
        return self._render(db_session,current_user,entry_id)

    @admin_required
    @get_session
    def post(self,current_user,db_session,entry_id=None):
        try:
            if request.form.get('action')=='withdraw':
                if entry_id is None:raise ValueError('Карточка не найдена.')
                changed=withdraw_entry(db_session,current_user.id,entry_id,request.form.get('expected_version',type=int))
            elif request.form.get('action')=='confirm':
                row,changed=save_entry(db_session,current_user.id,entry_id=entry_id,expected_version=request.form.get('expected_version',type=int),
                    term=request.form.get('term'),kind=request.form.get('kind'),definition=request.form.get('definition'),citation_id=request.form.get('citation_id',type=int),expected_citation_token=request.form.get('citation_token'))
                entry_id=row.id
            else:raise ValueError('Неизвестная операция.')
            db_session.commit();g.admin_audit_recorded=True
            flash('Решение сохранено.' if changed else 'Нет изменений.','success')
            return redirect(url_for('admin.dictionary_entry',entry_id=entry_id))
        except PermissionError:
            db_session.rollback();abort(403)
        except (ValueError,IntegrityError) as exc:
            db_session.rollback()
            return self._render(db_session,current_user,entry_id,error=_notice(exc),draft=request.form),409


class ArticleDictionaryAdmin(MethodView):
    def _render(self,db,actor,article_id,error=None):
        article=managed_article(db,actor,article_id,include_deleted=False)
        if article is None:abort(404)
        surface=request.args.get('surface','').strip()[:160]
        q=request.args.get('q','').strip()[:100];kind=request.args.get('kind','');page=_page()
        key=request.args.get('locator_key','')
        occurrences=[]
        if surface:
            try:occurrences=occurrence_choices(db,actor,article_id,surface)
            except ValueError as exc:error=str(exc)
        selected=next((x for x in occurrences if x['key']==key),None)
        terms,pages=public_page(db,q,kind,page)
        if page>max(1,pages):abort(404)
        return render_template('admin/articles/dictionary.html',current_user=actor,article=article,links=article_links(db,actor,article_id),
            surface=surface,q=q,kind=kind,page=page,pages=pages,kinds=KINDS,occurrences=occurrences,selected=selected,terms=terms,error=error)

    @login_required
    @get_session
    def get(self,current_user,db_session,article_id):
        return self._render(db_session,current_user,article_id)

    @login_required
    @get_session
    def post(self,current_user,db_session,article_id):
        try:
            action=request.form.get('action');version=request.form.get('expected_version',type=int)
            if action=='confirm':
                _,changed=confirm_link(db_session,current_user.id,article_id,entry_id=request.form.get('entry_id',type=int),
                    entry_version=request.form.get('entry_version',type=int),surface=request.form.get('surface'),
                    locator_key=request.form.get('locator_key'),expected_version=version)
            elif action=='withdraw':
                changed=withdraw_link(db_session,current_user.id,article_id,request.form.get('link_id',type=int),version)
            else:raise ValueError('Неизвестная операция.')
            db_session.commit();g.admin_audit_recorded=True
            flash('Решение сохранено.' if changed else 'Нет изменений.','success')
            return redirect(url_for('admin.article_dictionary',article_id=article_id))
        except PermissionError:
            db_session.rollback();abort(403)
        except (ValueError,IntegrityError) as exc:
            db_session.rollback()
            return self._render(db_session,current_user,article_id,error=_notice(exc)),409
