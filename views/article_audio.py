"""Article narration cabinet and bounded current-publication media endpoints."""
import re
from flask import abort, current_app, flash, redirect, render_template, request, Response, url_for
from flask.views import MethodView
from components.decorators.auth import login_required
from components.decorators.db import get_session
from services.article_audio import (AudioConflict,AudioUnavailable,binding,decide,editor_state,upload,
    private_media,private_media_slice,public_media,public_media_slice)
from setting import config

_RANGE=re.compile(r'bytes=(\d{0,10})-(\d{0,10})')


def feature_enabled():
    return bool(current_app.config.get('ARTICLE_AUDIO_ENABLED',False))


def _gate():
    if not feature_enabled():abort(404)


def _missing_media():
    return Response(status=404,headers={'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow, noarchive','X-Content-Type-Options':'nosniff'})


def _range(value,size):
    if not value:return 0,size-1,200
    match=_RANGE.fullmatch(value)
    if match is None or not any(match.groups()):raise ValueError
    left,right=match.groups()
    if not left:
        count=int(right)
        if count<=0:raise ValueError
        start=max(0,size-count);end=size-1
    else:
        start=int(left);end=min(size-1,int(right)) if right else size-1
        if start>=size or end<start:raise ValueError
    return start,end,206


def _response(row,fetch,*,private=False):
    headers={'Accept-Ranges':'bytes','Cache-Control':'no-store, private' if private else 'no-store',
        'X-Robots-Tag':'noindex, nofollow, noarchive','X-Content-Type-Options':'nosniff',
        'Cross-Origin-Resource-Policy':'same-origin','Content-Disposition':'inline', 'ETag':'"'+row.sha256+'"'}
    size=row.byte_size
    # HTTP Range is a GET request modifier, not a way to disclose private metadata.
    raw=request.headers.get('Range','') if request.method=='GET' else ''
    if raw and request.headers.get('If-Range') not in (None,headers['ETag']):raw=''
    try:start,end,status=_range(raw,size)
    except ValueError:
        return Response(status=416,headers={**headers,'Content-Range':f'bytes */{size}','Content-Length':'0'})
    length=end-start+1
    headers['Content-Length']=str(length)
    if status==206:headers['Content-Range']=f'bytes {start}-{end}/{size}'
    # HEAD intentionally does not read the binary. GET revalidates the live state in the slice query.
    body=b'' if request.method=='HEAD' else fetch(start,length)
    if body is None:return _missing_media()
    response=Response(body,status=status,mimetype=row.media_type,headers=headers)
    response.headers['Content-Length']=str(length)
    return response


class ArticleAudioView(MethodView):
    @login_required
    @get_session
    def get(self,current_user,db_session,article_id):
        _gate()
        try:actor,article,pending,published,history=editor_state(db_session,current_user.id,article_id)
        except (PermissionError,LookupError):abort(404)
        current=binding(article)
        return render_template('admin/articles/audio.html',article=article,actor=actor,pending=pending,published=published,history=history,current_digest=current)

    @login_required
    @get_session
    def post(self,current_user,db_session,article_id):
        _gate()
        action=request.form.get('operation','')
        try:
            if action=='upload':
                upload(db_session,current_user.id,article_id,expected_digest=request.form.get('current_digest',''),
                    expected_pending=request.form.get('expected_pending',-1,type=int),rights_confirmed=request.form.get('rights_confirmed')=='yes',file=request.files.get('audio'))
                message='Запись загружена в закрытый раздел. Требуется проверка администратора.'
            elif action in ('approve','reject','withdraw'):
                decide(db_session,current_user.id,article_id,request.form.get('narration_id',0,type=int),operation=action,
                    expected_state=request.form.get('expected_state',''),expected_digest=request.form.get('current_digest'),confirmed=request.form.get('review_confirmed')=='yes')
                message={'approve':'Аудиозапись опубликована для этой редакции.','reject':'Запись отклонена. Файл очищен.','withdraw':'Запись отозвана. Файл очищен.'}[action]
            else:raise ValueError('Некорректное действие.')
            db_session.commit();flash(message,'success')
        except PermissionError:
            db_session.rollback();abort(403)
        except LookupError:
            db_session.rollback();abort(404)
        except (ValueError,AudioUnavailable) as exc:
            db_session.rollback();flash(str(exc),'error')
        return redirect(url_for('admin.article_audio',article_id=article_id))


class PrivateAudioView(MethodView):
    @login_required
    @get_session
    def get(self,current_user,db_session,article_id,narration_id):
        _gate()
        try:
            row=private_media(db_session,current_user.id,article_id,narration_id)
            if row is None:return _missing_media()
            return _response(row,lambda start,length:private_media_slice(db_session,current_user.id,article_id,row,start,length),private=True)
        except (PermissionError,LookupError):return _missing_media()


class PublicAudioView(MethodView):
    @get_session
    def get(self,db_session,article_slug,narration_id):
        if not feature_enabled():return _missing_media()
        row=public_media(db_session,article_slug,narration_id)
        if row is None:return _missing_media()
        return _response(row,lambda start,length:public_media_slice(db_session,article_slug,row,start,length))


def install(app):
    app.config.setdefault('ARTICLE_AUDIO_ENABLED',config.ARTICLE_AUDIO_ENABLED)
    prefix=config.ADMIN_ROUTE_PREFIX
    app.add_url_rule(f'{prefix}/article/<int:article_id>/audio',view_func=ArticleAudioView.as_view('admin.article_audio'))
    app.add_url_rule(f'{prefix}/article/<int:article_id>/audio/<int:narration_id>/preview',view_func=PrivateAudioView.as_view('admin.article_audio_preview'))
    app.add_url_rule('/article/<article_slug>/audio/<int:narration_id>',view_func=PublicAudioView.as_view('public.article_audio_media'))
