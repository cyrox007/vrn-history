"""Private researcher workspace, authenticated using the existing session guard."""
from flask import abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask.views import MethodView
from sqlalchemy.exc import IntegrityError
from components.decorators.auth import login_required
from components.decorators.db import get_session
from services.research_review import ReviewConflict
from services.research_workspace import (KINDS, private_state, collection_command, item_command,
    public_target, submit_correction, integer, search_filters, saved_query_error)
from services.public_search import ENTITY_KIND_LABELS, MAX_QUERY, MAX_TERMS
from components.models import ThematicEmailPreference
from services.thematic_notifications import configure, email_consent_active, thematic_recommendations
from services.telegram_thematic import issue_link_code,configure_telegram
from services.article_discussion import comments_enabled, comment_binding, submit_comment, own_comments, withdraw_comment
from services.structured_search import EVENT_TYPE_LABELS, list_public_search_places


class Workspace(MethodView):
    @login_required
    @get_session
    def get(self,current_user,db_session):
        if 'find_source' in request.args:
            from services.public_sources import get_public_sources
            q=request.args.get('find_source','').strip()[:160]
            return jsonify(items=[{'id':r['id'],'label':r['reference'] or r['title']} for r in get_public_sources(db_session,q=q,per_page=20)['items']] if q else [])
        collections,items,targets,corrections=private_state(db_session,current_user.id)
        target_kind=request.args.get('target_kind')
        target_id=request.args.get('target_id',type=int)
        target=public_target(db_session,target_kind,target_id) if target_kind and target_id else None
        if (target_kind or target_id) and target is None:abort(404)
        prefill={};prefill_error=None
        if request.args.get('save_query')=='1':
            try:prefill=search_filters(db_session,{**request.args,'entity_kind':request.args.get('kind','')},'query')
            except ValueError as exc:prefill_error=str(exc)
        preference=db_session.get(ThematicEmailPreference,current_user.id)
        discussion_binding=comment_binding(db_session,target_id) if target_kind=="article" and comments_enabled() else None
        discussion=own_comments(db_session,current_user.id)
        telegram_available=current_app.config.get("THEMATIC_TELEGRAM_ENABLED",False)
        return render_template('admin/research_workspace/index.html',current_user=current_user,collections=collections,
            items=items,targets=targets,corrections=corrections,kinds=KINDS,target=target,target_kind=target_kind,target_id=target_id,
            email_preference=preference,email_active=email_consent_active(current_user,preference),
            telegram_available=telegram_available, thematic_recommendations=thematic_recommendations(db_session,current_user.id),
            discussion_binding=discussion_binding, discussion=discussion, discussion_enabled=comments_enabled(),
            entity_kinds=ENTITY_KIND_LABELS,event_types=EVENT_TYPE_LABELS,places=list_public_search_places(db_session),prefill=prefill,prefill_error=prefill_error,
            query_errors={item.id:saved_query_error(item) for item in items},max_query=MAX_QUERY,max_terms=MAX_TERMS)

    @login_required
    @get_session
    def post(self,current_user,db_session):
        data=request.get_json(silent=True) if request.is_json else request.form.to_dict()
        if not isinstance(data,dict) or any(type(v) not in (str,int,type(None)) for v in data.values()):return jsonify(error='Некорректная команда'),400
        action=data.get('action')
        one_time_code=None
        try:
            if action in {'create_collection','rename_collection','delete_collection'}:
                collection_command(db_session,current_user.id,data)
            elif action in {'create_item','update_item','delete_item'}:
                item_command(db_session,current_user.id,data)
            elif action=='submit_correction':submit_correction(db_session,current_user.id,data)
            elif action in {'enable_thematic_email','disable_thematic_email'}:
                configure(db_session,current_user.id,action=='enable_thematic_email')
            elif action in {"issue_telegram_code","enable_thematic_telegram"}:
                if not current_app.config.get("THEMATIC_TELEGRAM_ENABLED",False):
                    raise PermissionError("Канал Telegram не подключён")
                if action=="issue_telegram_code":one_time_code=issue_link_code(db_session,current_user.id)
                else:configure_telegram(db_session,current_user.id,True)
            elif action in {"disable_thematic_telegram","unlink_thematic_telegram"}:
                configure_telegram(db_session,current_user.id,False,unlink=action=="unlink_thematic_telegram")
            elif action=="submit_comment":
                if not comments_enabled():raise PermissionError("Комментарии отключены")
                submit_comment(db_session,current_user.id,data)
            elif action=="withdraw_comment":
                withdraw_comment(db_session,current_user.id,data)
            else:raise ValueError('Неизвестная команда')
            db_session.commit()
        except (ValueError,LookupError,PermissionError,ReviewConflict,IntegrityError) as exc:
            db_session.rollback()
            status=409 if isinstance(exc,(ReviewConflict,IntegrityError)) else 404 if isinstance(exc,LookupError) else 403 if isinstance(exc,PermissionError) else 400
            error='Запись уже существует или изменена' if isinstance(exc,IntegrityError) else str(exc)
            if request.is_json or request.headers.get('X-Requested-With')=='XMLHttpRequest':return jsonify(error=error),status
            flash(error,'error');return redirect(url_for('researcher.workspace'),303)
        if one_time_code:
            # One-time secret is not persisted in signed session cookies,
            # redirect URL or flash; return directly to its authenticated owner.
            if request.is_json or request.headers.get('X-Requested-With')=='XMLHttpRequest':return jsonify(ok=True,one_time_code=one_time_code)
            return render_template('admin/research_workspace/telegram_code.html',current_user=current_user,code=one_time_code)
        if request.is_json or request.headers.get('X-Requested-With')=='XMLHttpRequest':return jsonify(ok=True)
        flash('Изменения сохранены','success');return redirect(url_for('researcher.workspace'),303)


def install(app):
    app.add_url_rule('/researcher/',view_func=Workspace.as_view('researcher.workspace'))
    @app.after_request
    def researcher_privacy(response):
        if request.path.startswith('/researcher/'):
            response.headers['Cache-Control']='private, no-store, max-age=0'
            response.headers['X-Robots-Tag']='noindex, nofollow'
            response.headers['Referrer-Policy']='no-referrer'
        return response
