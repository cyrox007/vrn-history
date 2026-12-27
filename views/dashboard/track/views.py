"""Privacy-first opt-in public article statistics; historical data stays intact."""
import logging
from datetime import datetime, timezone

from flask import request, Response
from flask.views import MethodView
from sqlalchemy import select

from components.decorators.db import get_session
from components.models.article import Article, ArticleView
from services.analytics_privacy import (
    MAX_ANALYTICS_BODY, admit, consented_same_origin, enabled, validated_payload,
)

logger = logging.getLogger(__name__)


def reply(status):
    return Response(status=status, headers={"Cache-Control": "no-store"})


class TrackView(MethodView):
    @get_session
    def post(self, db_session):
        if not enabled():
            return reply(204)
        if not consented_same_origin():
            return reply(403)
        if request.mimetype != "application/json" or request.headers.get("Content-Encoding"):
            return reply(415)
        if request.content_length is None or request.content_length > MAX_ANALYTICS_BODY:
            return reply(413)
        raw = request.stream.read(MAX_ANALYTICS_BODY + 1)
        if len(raw) > MAX_ANALYTICS_BODY:
            return reply(413)
        data = validated_payload(raw)
        if data is None:
            return reply(400)
        if not admit(data["article_id"], data["event_nonce"]):
            return reply(204)
        try:
            # Lock just the published article while inserting the view. A
            # concurrent withdrawal cannot admit a draft as a public view.
            article_id = db_session.scalar(select(Article.id).where(
                Article.id == data["article_id"], Article.status == "published"
            ).with_for_update(read=True))
            if article_id is None:
                db_session.rollback()
                return reply(404)
            db_session.add(ArticleView(
                article_id=article_id,
                viewed_at=datetime.now(timezone.utc).replace(tzinfo=None, minute=0, second=0, microsecond=0),
                duration_seconds=data["duration"],
                scroll_depth=data["scroll_depth"],
                device_type=data["device_type"],
            ))
            db_session.commit()
        except Exception:
            db_session.rollback()
            # Neither request contents nor exception details may identify a reader.
            logger.warning("Optional article analytics write failed")
        return reply(204)
