"""Existing editor ACL and authenticated moderation, no parallel login."""
from flask import abort, flash,redirect, render_template,request,url_for
from flask.views import MethodView
from components.decorators.auth import login_required
from components.decorators.db import get_session
from services.article_discussion import comments_enabled,moderation_rows,moderate
from services.research_review import ReviewConflict
from setting import config


class ModerationView(MethodView):
    @login_required
    @get_session
    def get(self,current_user,db_session,article_id=None):
        if not comments_enabled():abort(404)
        after=max(0,min(2147483647,request.args.get("after",0,type=int)))
        try:rows,next_id=moderation_rows(db_session,current_user.id,article_id,after)
        except PermissionError:abort(403)
        except LookupError:abort(404)
        return render_template("admin/articles/comments.html",current_user=current_user,rows=rows,next_id=next_id,article_id=article_id)

    @login_required
    @get_session
    def post(self,current_user,db_session,article_id=None):
        if not comments_enabled():abort(404)
        if article_id is None:abort(400)
        try:
            moderate(db_session,current_user.id,article_id,request.form)
            db_session.commit()
        except PermissionError:db_session.rollback();abort(403)
        except LookupError:db_session.rollback();abort(404)
        except (ValueError,ReviewConflict) as exc:
            db_session.rollback();flash(str(exc),"error")
            return redirect(url_for("admin.article_comments",article_id=article_id),303)
        flash("Решение сохранено","success")
        return redirect(url_for("admin.article_comments",article_id=article_id),303)


def install(app):
    view=ModerationView.as_view("admin.article_comments")
    app.add_url_rule(f"{config.ADMIN_ROUTE_PREFIX}/comments",view_func=view,methods=["GET"])
    app.add_url_rule(f"{config.ADMIN_ROUTE_PREFIX}/article/<int:article_id>/comments",view_func=view,methods=["GET","POST"])
    @app.after_request
    def discussion_privacy(response):
        if request.endpoint=="admin.article_comments":
            response.headers["Cache-Control"]="private, no-store"
        elif comments_enabled() and request.endpoint in {"public.article_detail","public.article_detail_with_category"}:
            response.headers["Cache-Control"]="no-store"
        return response
