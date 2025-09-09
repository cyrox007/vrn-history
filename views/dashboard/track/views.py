import json
import uuid

from flask import request, Response, jsonify
from flask.views import MethodView
from user_agents import parse
import geoip2.database

from components.decorators.db import get_session
from components.models.article import ArticleView

from setting import config

# Глобальный reader (инициализируется один раз)
reader = geoip2.database.Reader(config.BASE_DIR + '/static/geo/GeoLite2-City.mmdb')

class TrackView(MethodView):
    @get_session
    def post(self, db_session):
        data = json.loads(request.get_data())
        article_id = data.get('article_id')
        duration = data.get('duration', 0)
        scroll_depth = data.get('scroll_depth', 0)

        # IP
        ip = request.headers.get('X-Forwarded-For', request.remote_addr).split(',')[0].strip()

        # User-Agent
        ua_string = request.headers.get('User-Agent', '')
        referrer = request.referrer

        # Парсим User-Agent
        user_agent = parse(ua_string)
        device_type = 'mobile' if user_agent.is_mobile else 'tablet' if user_agent.is_tablet else 'desktop'
        browser = user_agent.browser.family
        os = user_agent.os.family

        # GeoIP
        try:
            geo = reader.city(ip)
            country = geo.country.name
            city = geo.city.name
        except Exception as e:
            print(f"[GeoIP] Ошибка для IP {ip}: {e}")
            country = city = "Unknown"

        # Session ID
        session_id = request.cookies.get('view_session_id')
        if not session_id:
            session_id = str(uuid.uuid4())

        # Проверка: существует ли статья?
        article = db_session.query(ArticleView.__table__.metadata.tables['articles']).filter_by(id=article_id).first()
        if not article:
            return Response(status=404)

        try:
            view = ArticleView(
                article_id=article_id,
                ip_address=ip,
                user_agent=ua_string,
                referrer=referrer,
                session_id=session_id,
                duration_seconds=duration,
                scroll_depth=scroll_depth,
                country=country,
                city=city,
                device_type=device_type,
                browser=browser,
                os=os
            )
            print(view.__dict__)
            db_session.add(view)
            db_session.commit()

        except Exception as e:
            print(f"[TrackView] Ошибка: {e}")
            pass

        return Response(status=204)