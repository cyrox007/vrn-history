"""Read-only anonymous external contract; quotas shared by JSON and widgets."""
from datetime import date
import hashlib
import hmac
import json
from threading import Lock
from time import time
import re
from flask import current_app, jsonify, make_response, render_template, request
from flask.views import MethodView
from components.decorators.db import get_session
from services import public_api as service
from services.calendar_dates import parse_calendar_day, to_julian
from setting import cache, config
from utils.seo import public_url_for

WINDOW=60
CLIENT_LIMIT=120
GLOBAL_LIMIT=1200
_lock=Lock()


def _quota():
    # No trust in arbitrary X-Forwarded-For; deployed trusted proxy must supply
    # the actual remote address through the server/WSGI configuration.
    client=hmac.new(str(current_app.secret_key).encode(),(request.remote_addr or 'unknown').encode(),hashlib.sha256).hexdigest()
    stamp=int(time())//WINDOW
    prefix=current_app.config.get('CACHE_KEY_PREFIX',config.CACHE_KEY_PREFIX)
    keys=[f'{prefix}api-v1:client:{client}:{stamp}',f'{prefix}api-v1:global:{stamp}']
    if current_app.config.get('CACHE_TYPE')=='RedisCache':
        def bump(key):
            with config.redis.pipeline(transaction=True) as pipe:
                pipe.incr(key);pipe.expire(key,WINDOW*2)
                count,_=pipe.execute();return count
        # Already rate-limited clients cannot exhaust the shared quota simply
        # by sending more rejected requests. Both counters are worker-shared.
        return bump(keys[0])<=CLIENT_LIMIT and bump(keys[1])<=GLOBAL_LIMIT
    with _lock:
        def bump(key):
            count=int(cache.get(key) or 0)+1
            if not cache.set(key,count,timeout=WINDOW*2):raise RuntimeError('Quota unavailable')
            return count
        return bump(keys[0])<=CLIENT_LIMIT and bump(keys[1])<=GLOBAL_LIMIT


def _arguments(allowed):
    if len(request.query_string)>1024 or set(request.args)-set(allowed) or any(len(request.args.getlist(k))!=1 for k in request.args):
        raise ValueError('Недопустимые или повторяющиеся параметры')
    return request.args


def _integer(args,key,default,low,high):
    if key not in args:return default
    value=args[key]
    if not re.fullmatch(r'[0-9]{1,10}',value) or not low<=int(value)<=high:
        raise ValueError(f'Некорректный параметр {key}')
    return int(value)


def _page(args):
    q=args.get('q','').strip()
    if len(q)>100 or any(ord(c)<32 for c in q):raise ValueError('Запрос до 100 знаков')
    return q,_integer(args,'after_id',0,0,2147483647),_integer(args,'limit',20,1,service.MAX_LIST)


def _slug(value):
    # Existing slugs can be Cyrillic; never interpolate into SQL/HTML/URLs
    # outside parameter binding and url_for.
    if not isinstance(value,str) or not 1<=len(value)<=255 or any(ord(c)<32 for c in value):raise ValueError('Недопустимый слаг')
    return value


class ApiV1(MethodView):
    def __init__(self,resource,widget=False):self.resource=resource;self.widget=widget

    def _error(self,code,message):
        if self.widget:
            response=make_response(render_template('public/api/widget.html',title='Данные недоступны',error=message),code)
        else:
            response=jsonify(version='v1',error={'code':code,'message':message});response.status_code=code
        if code==429:response.headers['Retry-After']=str(WINDOW)
        return response

    @get_session
    def get(self,db_session,slug=None):
        try:allowed=_quota()
        except Exception as exc:
            current_app.logger.warning('A11 API quota unavailable: %s',type(exc).__name__)
            return self._error(503,'Сервис временно недоступен')
        if not allowed:return self._error(429,'Превышено ограничение запросов')
        try:
            op=self.resource
            if slug is not None:_slug(slug)
            if op in ('churches','people','publications','church_publications','person_publications'):
                args=_arguments(('q','after_id','limit'));q,after,limit=_page(args)
                if op in ('churches','people'):
                    data=service.entity_page(db_session,'church' if op=='churches' else 'person',q,after,limit)
                else:
                    entity=None
                    if slug is not None:
                        entity=service.entity_ref(db_session,'church' if op=='church_publications' else 'person',slug)
                        if entity is None:return self._error(404,'Материал не найден')
                    data=service.publication_page(db_session,q,after,limit,entity['id'] if entity else None)
                    if entity:data['entity']=entity
                if data['next_after_id'] is not None:
                    params={'after_id':data['next_after_id'],'limit':limit}
                    if q:params['q']=q
                    if slug is not None:params['slug']=slug
                    data['next_url']=public_url_for(request.endpoint,**params)
                else:data['next_url']=None
            elif op in ('church','person','publication'):
                _arguments(())
                data=service.publication_detail(db_session,slug) if op=='publication' else service.entity_detail(db_session,op,slug)
            elif op in ('history','rectors','photos'):
                args=_arguments(('year',));year=_integer(args,'year',None,1,9999)
                if op=='rectors' and year is None:raise ValueError('Для состава настоятелей укажите год')
                data=service.parish_api(db_session,slug,op,year)
            elif op=='calendar':
                args=_arguments(('date','style'));style=args.get('style','gregorian')
                if style not in ('gregorian','julian'):raise ValueError('Неизвестный календарный стиль')
                chosen=parse_calendar_day(args['date'],style) if 'date' in args else date.today()
                if style=='julian' and to_julian(chosen) is None:raise ValueError('Дата вне поддерживаемого диапазона')
                data=service.calendar_api(db_session,chosen)
            else:return self._error(404,'Материал не найден')
        except (ValueError,OverflowError) as exc:
            return self._error(400,str(exc))
        if data is None:return self._error(404,'Материал не найден')
        if self.widget:return render_template('public/api/widget.html',title=TITLES[op],resource=op,data=data)
        return jsonify(version='v1',data=data)


TITLES={'churches':'Храмы','people':'Исторические персоны','church':'Карточка храма','person':'Биография',
        'publications':'Публикации','publication':'Публикация','church_publications':'Публикации о храме',
        'person_publications':'Публикации о персоне','history':'История храма','rectors':'Настоятели по году',
        'photos':'Исторические фотографии','calendar':'Исторический календарь'}
ROUTES={'churches':'churches','people':'people','church':'churches/<slug>','person':'people/<slug>',
        'publications':'publications','publication':'publications/<slug>','church_publications':'churches/<slug>/publications',
        'person_publications':'people/<slug>/publications','history':'churches/<slug>/history',
        'rectors':'churches/<slug>/rectors','photos':'churches/<slug>/photos','calendar':'calendar'}


def install(app):
    for op,path in ROUTES.items():
        app.add_url_rule('/api/v1/'+path,view_func=ApiV1.as_view('public.api_v1_'+op,op),methods=['GET'])
        app.add_url_rule('/widgets/v1/'+path,view_func=ApiV1.as_view('public.widget_v1_'+op,op,True),methods=['GET'])
    @app.after_request
    def api_headers(response):
        endpoint=request.endpoint or ''
        if endpoint.startswith(('public.api_v1_','public.widget_v1_')):
            # No client or CDN stale cache after withdrawal; only the
            # transaction-versioned metadata cache is internal.
            response.headers['Cache-Control']='no-store'
            response.headers['X-Robots-Tag']='noindex, nofollow'
            response.headers['Referrer-Policy']='no-referrer'
            if endpoint.startswith('public.api_v1_'):
                if response.status_code>=400 and not response.is_json:
                    response.set_data(json.dumps({'version':'v1','error':{'code':response.status_code,'message':'Данные недоступны'}},ensure_ascii=False))
                    response.mimetype='application/json'
                response.headers['Access-Control-Allow-Origin']='*'
                response.headers['Access-Control-Allow-Methods']='GET, HEAD, OPTIONS'
            elif response.status_code==200 and request.method in ('GET','HEAD'):
                # Deliberately embeddable isolated, scriptless document only.
                response.headers['Content-Security-Policy']="default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors *"
                response.headers.pop('X-Frame-Options',None)
        return response
