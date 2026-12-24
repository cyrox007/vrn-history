"""Явная подготовка закрытого кандидата из проверенного фрагмента OCR."""
from flask import abort, flash, g, redirect, render_template, request, url_for
from flask.views import MethodView
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.models import HistoricalEntity
from services.archive_ocr_proposals import (current_fragment,citation_choices,cited_article,register_ocr_question)
from services.historical_editor import choices
from services.research_review import ReviewConflict


def _url(source_id,page_id,fragment_id,**extra):
    return url_for('admin.archive_ocr_proposal',source_id=source_id,page_id=page_id,fragment_id=fragment_id,**extra)


def _render(db,actor,source_id,page_id,fragment_id,*,citation_id=None,draft=None):
    try:
        page,fragment=current_fragment(db,actor,source_id,page_id,fragment_id)
    except ReviewConflict:
        abort(404)
    q=request.args.get('q','').strip()[:100]
    after=request.args.get('after',0,type=int)
    cite=article=None
    rows=[];next_after=None;entities=[];next_page=None
    entity_q=request.args.get('entity_q','').strip()[:100]
    entity_page=request.args.get('entity_page',1,type=int)
    if citation_id:
        try:
            cite,article=cited_article(db,actor,page,citation_id)
            selected_id=draft.get('entity_id',type=int) if draft is not None else None
            result=choices(db,actor.id,article.id,'entity',entity_q,page=entity_page,selected_id=selected_id)
        except ReviewConflict:
            flash('Точная ссылка статьи изменилась. Выберите другую статью.','error')
            return redirect(_url(source_id,page_id,fragment_id))
        except ValueError:
            abort(400)
        entities=result['choices'];next_page=result['next_page']
        if result.get('selected') and all(item['id']!=result['selected']['id'] for item in entities):
            entities.insert(0,result['selected'])
        ids={item['id'] for item in entities}
        meta={row.id:(row.kind,row.slug) for row in db.execute(select(HistoricalEntity.id,HistoricalEntity.kind,HistoricalEntity.slug).where(HistoricalEntity.id.in_(ids)))} if ids else {}
        for item in entities:
            kind,slug=meta.get(item['id'],('',''))
            item['detail']=' · '.join(filter(None,[{'person':'Персона','church':'Храм','place':'Место'}.get(kind,kind),slug]))
    else:
        try:rows,next_after=citation_choices(db,actor,page,q,after)
        except ValueError:abort(400)
    return render_template('admin/settings/archive_ocr_proposal.html',current_user=actor,page=page,fragment=fragment,
        rows=rows,next_after=next_after,q=q,citation=cite,article=article,entities=entities,entity_q=entity_q,
        entity_page=entity_page,next_page=next_page,draft=draft or {})


class ArchiveOCRProposalAdmin(MethodView):
    @admin_required
    @get_session
    def get(self,current_user,db_session,source_id,page_id,fragment_id):
        citation_id=request.args.get('citation_id',type=int)
        if 'citation_id' in request.args and not citation_id:abort(400)
        return _render(db_session,current_user,source_id,page_id,fragment_id,citation_id=citation_id)

    @admin_required
    @get_session
    def post(self,current_user,db_session,source_id,page_id,fragment_id):
        citation_id=request.form.get('citation_id',type=int)
        try:
            occurrence_raw=request.form.get('occurrence','').strip()
            occurrence=None
            if occurrence_raw:
                occurrence=request.form.get('occurrence',type=int)
                if occurrence is None or occurrence<1:raise ValueError('Укажите номер вхождения от 1.')
                occurrence-=1
            row,changed=register_ocr_question(db_session,current_user.id,source_id=source_id,page_id=page_id,
                fragment_id=fragment_id,citation_id=citation_id,entity_id=request.form.get('entity_id',type=int),
                excerpt=request.form.get('excerpt'),reason=request.form.get('reason'),occurrence=occurrence)
            article_id=row.article_id
            db_session.commit();g.admin_audit_recorded=True
            flash('Закрытый кандидат передан в научную очередь.' if changed else 'Такой кандидат уже есть. Его решение сохранено.','success')
            return redirect(url_for('admin.articles_edit',article_id=article_id,research=1))
        except PermissionError:
            db_session.rollback();abort(403)
        except (ValueError,IntegrityError) as exc:
            db_session.rollback()
            flash(str(exc) if isinstance(exc,ValueError) else 'Конфликт данных. Обновите страницу.','error')
            return _render(db_session,current_user,source_id,page_id,fragment_id,citation_id=citation_id,draft=request.form)
