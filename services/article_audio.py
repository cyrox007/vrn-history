"""Bounded, version-bound editorial article narration; no automated narration."""
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from json import dumps
from pathlib import PurePath
import re
import subprocess
from threading import BoundedSemaphore
import wave

from sqlalchemy import func, select
from components.models.article import Article
from components.models.article_audio import ArticleNarration
from components.models.user import User
from services.historical_access import article_manageable
from services.admin_audit import stage_activity
from setting import config

MAX_AUDIO_BYTES=6*1024*1024
MAX_DURATION_MS=30*60*1000
_VALIDATE_SLOT=BoundedSemaphore(1)


class AudioConflict(ValueError):
    pass


class AudioUnavailable(RuntimeError):
    pass


def binding(article):
    """Timestamp alone is not enough; include exact stored reading material and identity."""
    def stamp(value):return value.isoformat() if value is not None else None
    payload=[article.id,article.slug,article.title,article.content,article.status,article.category_id,
             stamp(article.created_at),stamp(article.updated_at)]
    return sha256(dumps(payload,ensure_ascii=False,separators=(',',':')).encode('utf-8')).hexdigest()


def _duration(milliseconds):
    if not 100<=milliseconds<=MAX_DURATION_MS:
        raise ValueError('Длительность записи должна быть от 0,1 секунды до 30 минут.')
    return milliseconds


def _wav(data):
    try:
        with wave.open(BytesIO(data),'rb') as reader:
            count,channels,width,rate=reader.getnframes(),reader.getnchannels(),reader.getsampwidth(),reader.getframerate()
            if channels not in (1,2) or width not in (1,2) or not 8000<=rate<=48000 or reader.getcomptype()!='NONE':
                raise ValueError('Для WAV допустим PCM, 8/16 бит, 8–48 кГц, один или два канала.')
            milliseconds=_duration(count*1000//rate)
            pcm=reader.readframes(count)
            if len(pcm)!=count*channels*width:
                raise ValueError('Запись WAV обрезана.')
        output=BytesIO()
        with wave.open(output,'wb') as writer:
            writer.setparams((channels,width,rate,count,'NONE','not compressed'));writer.writeframes(pcm)
        return output.getvalue(),milliseconds
    except (wave.Error,EOFError,OverflowError) as exc:
        raise ValueError('Не удалось прочитать PCM WAV.') from exc


def _ffmpeg(args,data):
    command=[config.ARTICLE_AUDIO_FFMPEG,'-nostdin','-hide_banner','-loglevel','error','-xerror','-threads','1','-filter_threads','1','-max_alloc','16777216','-protocol_whitelist','pipe','-f','mp3','-i','pipe:0',*args]
    try:
        return subprocess.run(command,input=data,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=12,check=True).stdout
    except FileNotFoundError as exc:
        raise AudioUnavailable('Для проверки MP3 не установлен FFmpeg. Используйте WAV или обратитесь к администратору.') from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError('Не удалось проверить MP3 в пределах времени. Сократите запись.') from exc
    except (subprocess.CalledProcessError,OSError) as exc:
        raise ValueError('Не удалось прочитать корректный MP3.') from exc


def _decode_mp3(data):
    # Full decode bounded at 30 min + one second; no output files or network.
    progress=_ffmpeg(['-map','0:a:0','-vn','-sn','-dn','-t','1801','-ac','1','-ar','8000',
        '-progress','pipe:1','-nostats','-f','null','pipe:1'],data)
    stamps=re.findall(rb'^out_time_us=(\d+)\r?$',progress,re.M)
    if not stamps or b'progress=end' not in progress:
        raise ValueError('Не удалось подтвердить длительность MP3.')
    return _duration(int(stamps[-1])//1000)


def _mp3(data):
    # Verify original and normalized streams; do not silently accept a truncated decode.
    original_duration=_decode_mp3(data)
    # Audio payload is copied, not re-encoded. Strip tags, attached pictures and chapters.
    normalized=_ffmpeg(['-map','0:a:0','-vn','-sn','-dn','-c:a','copy','-map_metadata','-1','-map_chapters','-1',
        '-write_xing','0','-id3v2_version','0','-write_id3v1','0','-f','mp3','pipe:1'],data)
    if not normalized or len(normalized)>MAX_AUDIO_BYTES:
        raise ValueError('Размер MP3 превышает 6 МиБ.')
    duration=_decode_mp3(normalized)
    # Removing optional gapless/Xing tags can change decoder padding by a few frames.
    if abs(duration-original_duration)>120:
        raise ValueError('Не удалось сохранить длительность записи MP3.')
    return normalized,duration


def audio_info(file):
    if file is None or not file.filename:
        raise ValueError('Выберите собственную аудиозапись WAV или MP3.')
    extension=PurePath(file.filename).suffix.lower();mime=(file.mimetype or '').lower()
    if extension=='.wav' and mime in ('','application/octet-stream','audio/wav','audio/x-wav','audio/wave','audio/vnd.wave'):
        parser,media=_wav,'audio/wav'
    elif extension=='.mp3' and mime in ('','application/octet-stream','audio/mpeg','audio/mp3','audio/x-mp3'):
        parser,media=_mp3,'audio/mpeg'
    else:raise ValueError('Допустимы только файлы WAV и MP3 соответствующего формата.')
    data=file.stream.read(MAX_AUDIO_BYTES+1)
    if not data or len(data)>MAX_AUDIO_BYTES:
        raise ValueError('Размер записи должен быть не более 6 МиБ.')
    if not _VALIDATE_SLOT.acquire(blocking=False):raise AudioUnavailable('Проверка аудиозаписи занята. Повторите позже.')
    try:normalized,duration=parser(data)
    finally:_VALIDATE_SLOT.release()
    if not 1<=len(normalized)<=MAX_AUDIO_BYTES:raise ValueError('Размер записи превышает 6 МиБ.')
    return dict(audio_data=normalized,media_type=media,byte_size=len(normalized),duration_ms=duration,sha256=sha256(normalized).hexdigest())


def _actor_article(db,actor_id,article_id,*,admin=False,lock=False):
    query=select(User).where(User.id==actor_id)
    if lock:query=query.with_for_update(read=True)
    actor=db.scalar(query.execution_options(populate_existing=True))
    if actor is None or not actor.can_access_admin or (admin and not actor.is_admin):
        raise PermissionError('Недостаточно редакционных полномочий.')
    query=select(Article).where(Article.id==article_id,article_manageable(actor,include_deleted=True))
    if lock:query=query.with_for_update()
    article=db.scalar(query.execution_options(populate_existing=True))
    if article is None:raise LookupError('Статья не найдена.')
    return actor,article


def _audit(db,actor,audio,action):
    stage_activity(db_session=db,user_id=actor.id,username=actor.username,action='article.audio.'+action,
        entity_type='article_narration',entity_id=audio.id,description='Редакционное решение по аудиоверсии статьи',
        changes={'article_id':audio.article_id,'state':audio.state,'sha256':audio.sha256,'article_digest':audio.article_digest})


def _active(db,article_id,state):
    return db.scalar(select(ArticleNarration).where(ArticleNarration.article_id==article_id,ArticleNarration.state==state).with_for_update().execution_options(populate_existing=True))


def _retire(db,actor,row,state):
    row.state=state;row.audio_data=None;row.retired_at=datetime.utcnow()
    _audit(db,actor,row,state)
    db.flush()


def editor_state(db,actor_id,article_id):
    actor,article=_actor_article(db,actor_id,article_id)
    rows=db.scalars(select(ArticleNarration).where(ArticleNarration.article_id==article_id).order_by(ArticleNarration.id.desc()).limit(22)).all()
    # Active rows may be older than a limited history page.
    active=db.scalars(select(ArticleNarration).where(ArticleNarration.article_id==article_id,ArticleNarration.state.in_(['pending','published']))).all()
    pending=next((x for x in active if x.state=='pending'),None);published=next((x for x in active if x.state=='published'),None)
    return actor,article,pending,published,[row for row in rows if row.state not in ('pending','published')][:20]


def upload(db,actor_id,article_id,*,expected_digest,expected_pending,rights_confirmed,file):
    if rights_confirmed is not True:raise ValueError('Подтвердите право на размещение записи.')
    if type(expected_pending) is not int or expected_pending<0 or not re.fullmatch(r'[0-9a-f]{64}',expected_digest or ''):
        raise ValueError('Некорректная версия записи.')
    # Reject foreign article before expensive validation; recheck ACL and exact saved revision under lock afterwards.
    _,article=_actor_article(db,actor_id,article_id)
    if article.status!='published' or binding(article)!=expected_digest:raise AudioConflict('Сохранённая публикация изменилась. Обновите страницу.')
    data=audio_info(file)
    actor,article=_actor_article(db,actor_id,article_id,lock=True)
    if article.status!='published' or binding(article)!=expected_digest:raise AudioConflict('Публикация изменилась во время загрузки.')
    pending=_active(db,article_id,'pending')
    if (pending.id if pending else 0)!=expected_pending:raise AudioConflict('Закрытая запись уже изменена. Обновите страницу.')
    if pending and pending.article_digest==expected_digest and pending.sha256==data['sha256']:
        return pending  # An explicit identical retry is a no-op, not another stored recording.
    if db.bind.dialect.name=='postgresql':db.execute(select(func.pg_advisory_xact_lock(func.hashtext('vrn:article-audio-quota'))))
    used=db.scalar(select(func.coalesce(func.sum(ArticleNarration.byte_size),0)).where(ArticleNarration.state.in_(['pending','published'])))
    if used-(pending.byte_size if pending else 0)+data['byte_size']>config.ARTICLE_AUDIO_LIBRARY_BYTES:
        raise ValueError('Исчерпан общий лимит аудиотеки. Обратитесь к администратору.')
    if pending:_retire(db,actor,pending,'replaced')
    row=ArticleNarration(article_id=article.id,uploaded_by=actor.id,article_updated_at=article.updated_at,article_digest=expected_digest,state='pending',**data)
    db.add(row);db.flush();_audit(db,actor,row,'upload');return row


def decide(db,actor_id,article_id,narration_id,*,operation,expected_state,expected_digest=None,confirmed=False):
    if operation not in ('approve','reject','withdraw'):raise ValueError('Некорректное действие.')
    actor,article=_actor_article(db,actor_id,article_id,admin=operation in ('approve','reject'),lock=True)
    row=db.scalar(select(ArticleNarration).where(ArticleNarration.article_id==article_id,ArticleNarration.id==narration_id).with_for_update().execution_options(populate_existing=True))
    if row is None:raise LookupError('Запись не найдена.')
    if row.state!=expected_state or row.state not in ('pending','published'):raise AudioConflict('Состояние записи изменилось. Обновите страницу.')
    if operation=='approve':
        if row.state!='pending' or not confirmed:raise ValueError('Подтвердите прослушивание и соответствие записи статье.')
        if article.status!='published' or row.article_updated_at!=article.updated_at or row.article_digest!=binding(article) or row.article_digest!=expected_digest:
            raise AudioConflict('Запись относится к прежней редакции; нужна новая проверенная запись.')
        old=_active(db,article_id,'published')
        if old:_retire(db,actor,old,'replaced')
        row.state='published';row.reviewed_by=actor.id;row.reviewed_at=datetime.utcnow();_audit(db,actor,row,'approve');db.flush()
    else:
        if operation=='reject' and row.state!='pending':raise ValueError('Отклонить можно только закрытую запись.')
        _retire(db,actor,row,'rejected' if operation=='reject' else 'withdrawn')
    return row


def _public_query(slug=None,article_id=None,narration_id=None):
    a=ArticleNarration
    conditions=[a.article_id==Article.id,a.state=='published',Article.status=='published',a.article_updated_at.is_not_distinct_from(Article.updated_at)]
    if article_id is not None:conditions.append(Article.id==article_id)
    if slug is not None:conditions.append(Article.slug==slug)
    if narration_id is not None:conditions.append(a.id==narration_id)
    return conditions


def public_audio_info(db,rendered_article):
    """No audio blobs in the ordinary article render; verify even a cached reading DTO."""
    a=ArticleNarration
    result=db.execute(select(Article,a).join(a,a.article_id==Article.id).where(*_public_query(article_id=rendered_article.id)).execution_options(populate_existing=True)).one_or_none()
    if result is None:return None
    article,row=result
    if row.article_digest!=binding(article) or row.article_digest!=binding(rendered_article):return None
    return {'id':row.id,'duration_ms':row.duration_ms,'media_type':row.media_type}


def public_media(db,slug,narration_id):
    a=ArticleNarration
    result=db.execute(select(Article,a).join(a,a.article_id==Article.id).where(*_public_query(slug=slug,narration_id=narration_id)).execution_options(populate_existing=True)).one_or_none()
    if result is None:return None
    article,row=result
    return row if row.article_digest==binding(article) else None


def public_media_slice(db,slug,row,start,length):
    """Second SQL snapshot revalidates visibility, revision and immutable recording identity before reading only the requested bytes."""
    a=ArticleNarration
    result=db.execute(select(Article,a,func.substr(a.audio_data,start+1,length)).join(a,a.article_id==Article.id)
        .where(*_public_query(slug=slug,narration_id=row.id),a.sha256==row.sha256,a.byte_size==row.byte_size)
        .execution_options(populate_existing=True)).one_or_none()
    if result is None:return None
    article,latest,data=result
    if latest.article_digest!=binding(article) or data is None or len(data)!=length:return None
    return bytes(data)


def private_media(db,actor_id,article_id,narration_id):
    _actor_article(db,actor_id,article_id)
    return db.scalar(select(ArticleNarration).where(ArticleNarration.article_id==article_id,ArticleNarration.id==narration_id,ArticleNarration.state.in_(['pending','published'])).execution_options(populate_existing=True))


def private_media_slice(db,actor_id,article_id,row,start,length):
    a=ArticleNarration
    actor,article=_actor_article(db,actor_id,article_id,lock=True)
    value=db.execute(select(func.substr(a.audio_data,start+1,length)).where(a.id==row.id,a.article_id==article.id,a.sha256==row.sha256,a.state.in_(['pending','published']))).scalar_one_or_none()
    return bytes(value) if value is not None and len(value)==length else None
