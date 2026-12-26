from datetime import date, timedelta
from flask import render_template, request, abort, url_for
from services.calendar_dates import parse_calendar_day, iso_parts, to_julian
from services.historical_calendar import calendar_day
from components.models import Article
from services.historical_entities import public_endpoint_for_kind
from utils.seo import public_url_for
from flask.views import MethodView

from components.decorators.db import get_session
from services.public_content import get_public_category_tree, get_public_home


class MainPage(MethodView):
    @get_session
    def get(self, db_session):
        page = get_public_home(db_session)
        return render_template(
            'public/home/index.html',
            latest_articles=page.latest_articles,
            pages=page.pages,
            today_commemorations=page.today_commemorations,
            articles_count=page.articles_count,
            historical_calendar=calendar_day(db_session,date.today()),
            calendar_entity_endpoint=public_endpoint_for_kind,
            nav_categories=get_public_category_tree(db_session),
        )
    
class DirectoryPage(MethodView):
    def get(self):
        context = {
            "articles": []
        }
        return render_template('/', **context)


class CalendarPage(MethodView):
    @get_session
    def get(self, db_session):
        style=request.args.get("style","gregorian")
        if style not in ("gregorian","julian"):
            abort(400)
        raw=request.args.get("date")
        try:
            selected=parse_calendar_day(raw,style) if raw is not None else date.today()
        except (ValueError,OverflowError):
            abort(400)
        result=calendar_day(db_session,selected)
        # Move by one civil day, then express the result in the user's
        # selected calendar (including Julian leap days and year boundaries).
        def selected_style_value(day):
            return iso_parts(to_julian(day)) if style=="julian" else day.isoformat()

        value=selected_style_value(selected)
        if value is None:
            abort(400)
        return render_template("public/home/calendar.html", historical_calendar=result,
            today_commemorations=Article.get_today_commemorations(db_session,today=selected),
            calendar_entity_endpoint=public_endpoint_for_kind, style=style, selected_value=value,
            previous=selected_style_value(selected-timedelta(days=1)) if selected>date.min else None,
            following=selected_style_value(selected+timedelta(days=1)) if selected<date.max else None,
            query_date=raw is not None or style!="gregorian", data={"pages":1,"page":1}, canonical_url=public_url_for("public.calendar"),
            nav_categories=get_public_category_tree(db_session))
