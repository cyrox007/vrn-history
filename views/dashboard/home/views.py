import hashlib
import logging
from urllib.parse import urlparse

from flask import flash, redirect, render_template, request, session, url_for
from flask.views import MethodView
from sqlalchemy import select,func
from sqlalchemy.exc import SQLAlchemyError
from services.research_review import question_article_ids

from components.decorators.auth import _session_user, login_required, _login_redirect
from components.decorators.db import get_session
from components.forms.login import (
    CHURCH_RANK_MONK,
    CHURCH_RANK_NON_MONK,
    LoginForm,
    RegistrationForm,
)
from components.models.article import Article, ArticleView
from components.models.user import User
from components.forms.profileEdit import OwnPasswordForm
from services.admin_audit import stage_user_activity
from setting import cache, config

logger = logging.getLogger(__name__)


def _safe_next_url(target: str | None, *, role=None) -> str:
    fallback = url_for("researcher.workspace" if role == "researcher" else "admin.dashboard")
    if not target:
        return fallback
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc or not target.startswith("/"):
        return fallback
    if role == "researcher" and parsed.path != fallback:
        return fallback
    return target


def _login_attempt_key(login: str) -> str:
    identity = f"{request.remote_addr or 'unknown'}:{login.casefold()}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"admin-login-attempts:{digest}"


def _get_login_attempts(key: str) -> int:
    try:
        return int(cache.get(key) or 0)
    except Exception:
        logger.warning("Не удалось прочитать счётчик попыток входа", exc_info=True)
        return 0


def _register_failed_login(key: str) -> None:
    try:
        cache.set(
            key,
            _get_login_attempts(key) + 1,
            timeout=config.LOGIN_BLOCK_SECONDS,
        )
    except Exception:
        logger.warning("Не удалось обновить счётчик попыток входа", exc_info=True)


def _clear_live_presence(user_id) -> None:
    """Best-effort presence cleanup; drafts must survive logout/account switch."""
    if not user_id:
        return
    try:
        from services.admin_live_state import delete_user_live_state

        delete_user_live_state(user_id)
    except Exception:
        logger.warning("Не удалось очистить live-state пользователя %s", user_id, exc_info=True)


def _client_ip():
    forwarded = (request.headers.get("X-Forwarded-For") or "").split(",", 1)[0].strip()
    return forwarded or request.remote_addr


def _build_analytics_summary(daily_views, heatmap_data):
    """Build small, comparable KPIs for the same seven-day period."""
    views = daily_views.get("views", [])
    dates = daily_views.get("dates", [])
    total_views = sum(views)
    average_daily_views = round(total_views / len(views), 1) if views else 0

    best_day_label = "—"
    best_day_views = 0
    if total_views > 0 and views and dates:
        best_index = max(range(len(views)), key=views.__getitem__)
        best_day_label = dates[best_index].strftime("%d.%m")
        best_day_views = views[best_index]

    peak_hour = None
    peak_hour_views = 0
    if heatmap_data and max(heatmap_data, default=0) > 0:
        peak_hour = max(range(len(heatmap_data)), key=heatmap_data.__getitem__)
        peak_hour_views = heatmap_data[peak_hour]

    period_label = "Последние 7 дней"
    if dates:
        period_label = (
            f"{dates[0].strftime('%d.%m')}–{dates[-1].strftime('%d.%m.%Y')}"
        )

    return {
        "total_views": total_views,
        "average_daily_views": average_daily_views,
        "best_day_label": best_day_label,
        "best_day_views": best_day_views,
        "peak_hour": peak_hour,
        "peak_hour_views": peak_hour_views,
        "period_label": period_label,
    }


class DashboardPage(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session=None):
        top_articles = ArticleView.top_articles(db_session, actor=current_user)
        device_stats = ArticleView.device_stats(db_session)
        daily_views = ArticleView.daily_views(db_session, days=7)
        heatmap_data = ArticleView.hourly_activity(db_session, days=7)
        engagement_stats = ArticleView.engagement_stats(db_session, limit=10, actor=current_user)
        quality_stats = Article.content_quality_stats(db_session,current_user.id)
        research_type=request.args.get("research_type") or None
        if research_type not in {None,"assertion","citation","event","relation","profile","ocr_entity","correction"}:research_type=None
        if research_type=="ocr_entity" and not current_user.is_admin:research_type=None
        research_status=request.args.get("research_status") or None
        if research_status not in {None,"pending","deferred"}:research_status=None
        research_page=max(1,request.args.get("research_page",1,type=int))
        total=db_session.scalar(select(func.count()).select_from(
            question_article_ids(db_session,current_user.id,research_type,research_status).subquery()))
        research_pages=max(1,(total+24)//25)
        research_page=min(research_page,research_pages)
        quality_totals={'empty_content':quality_stats['empty'],'no_preview':quality_stats['no_preview'],
                        'no_category':quality_stats['no_category'],'draft':quality_stats['draft']}
        quality_kind=request.args.get('quality_kind')
        if quality_kind not in quality_totals:quality_kind=None
        quality_pages={key:max(1,(count+24)//25) for key,count in quality_totals.items()}
        quality_current={key:1 for key in quality_totals}
        if quality_kind:
            quality_current[quality_kind]=min(quality_pages[quality_kind],max(1,request.args.get('quality_page',1,type=int)))
        quality_offsets={key:(page-1)*25 for key,page in quality_current.items()}
        problematic_articles = Article.get_problematic_articles(db_session,current_user.id,
           research_offset=(research_page-1)*25,research_limit=25,research_type=research_type,research_status=research_status,
           quality_offsets=quality_offsets,quality_limit=25)

        # Новая очередь доступна сервису; полноценный визуальный блок относится к А02.2.
        research_queue = problematic_articles.pop('research', [])
        return render_template(
            "admin/home/dashboard.html",
            current_user=current_user,
            top_articles=top_articles,
            device_stats=device_stats,
            daily_views=daily_views,
            heatmap_data=heatmap_data,
            engagement_stats=engagement_stats,
            quality_stats=quality_stats,
            problematic_articles=problematic_articles,
            quality_totals=quality_totals,quality_kind=quality_kind,quality_current=quality_current,quality_pages=quality_pages,
            research_queue=research_queue,research_type=research_type,research_status=research_status,
            research_page=research_page,research_pages=research_pages,research_total=total,
            analytics_summary=_build_analytics_summary(daily_views, heatmap_data),
        )


class LoginPage(MethodView):
    def get(self):
        return render_template("admin/auth/login.html", form=LoginForm())

    @get_session
    def post(self, db_session):
        form = LoginForm()
        if not form.validate_on_submit():
            return render_template("admin/auth/login.html", form=form), 400

        login_input = form.username_or_email.data.strip()
        attempt_key = _login_attempt_key(login_input)
        if _get_login_attempts(attempt_key) >= config.LOGIN_MAX_ATTEMPTS:
            flash("Слишком много попыток входа. Повторите позднее.", "error")
            return render_template("admin/auth/login.html", form=form), 429

        try:
            user = User.get_by_username_or_email(db_session, login_input)
            if user and user.check_password(form.password.data) and user.can_login:
                try:
                    cache.delete(attempt_key)
                except Exception:
                    logger.warning("Не удалось сбросить счётчик входа", exc_info=True)

                next_page = _safe_next_url(request.args.get("next"), role=user.role)
                previous_user_id = session.get("user_id")
                _clear_live_presence(previous_user_id)
                session.clear()
                session["user_id"] = user.id
                session["username"] = user.username
                session["session_version"] = user.session_version
                session.permanent = True
                if user.must_change_password:
                    return redirect(url_for("auth.change_password"))
                return redirect(next_page)

            _register_failed_login(attempt_key)
            flash("Неверные имя пользователя или пароль", "error")
            return render_template("admin/auth/login.html", form=form), 401
        except Exception:
            db_session.rollback()
            logger.exception("Ошибка при входе в административную панель")
            flash("Не удалось выполнить вход. Повторите позднее.", "error")
            return render_template("admin/auth/login.html", form=form), 500


class OwnPasswordPage(MethodView):
    @get_session
    def get(self, db_session):
        user = _session_user()
        if user is None:
            return _login_redirect()
        return self._render(user, OwnPasswordForm())

    @staticmethod
    def _render(user, form, status=200):
        # При вынужденной смене доступна только эта форма и выход, а не меню панели.
        return render_template("admin/auth/change_password.html", form=form,
                               mandatory=user.must_change_password), status

    @get_session
    def post(self, db_session):
        user = _session_user()
        if user is None:
            return _login_redirect()
        form = OwnPasswordForm()
        if not form.validate_on_submit():
            return self._render(user, form, 400)
        old_version = session.get("session_version", 0)
        user = db_session.get(User, user.id, with_for_update=True, populate_existing=True)
        if user is None or not user.can_login or user.session_version != old_version:
            session.clear()
            return _login_redirect()
        if not user.check_password(form.current_password.data):
            form.current_password.errors.append("Неверный текущий пароль")
            return self._render(user, form, 400)
        if form.password.data == form.current_password.data:
            form.password.errors.append("Выберите пароль, отличный от текущего")
            return self._render(user, form, 400)
        user.replace_password(form.password.data, temporary=False)
        user_id, username, version, role = user.id, user.username, user.session_version, user.role
        try:
            stage_user_activity(db_session, actor_id=user_id, username=username,
                                target_id=user_id, action="user.password",
                                description="Смена собственного пароля",
                                changes={"temporary": False}, revoke=True, ip_address=_client_ip())
            db_session.commit()
        except SQLAlchemyError as exc:
            db_session.rollback()
            logger.error("Не удалось изменить пароль: %s", type(exc).__name__)
            flash("Не удалось изменить пароль.", "error")
            return self._render(user, form, 500)
        _clear_live_presence(user_id)
        # После подтверждённой смены только эта сессия получает новую версию.
        session.clear()
        session.update(user_id=user_id, username=username, session_version=version)
        session.permanent = True
        flash("Пароль изменён. Прежние сеансы завершены.", "success")
        return redirect(_safe_next_url(None, role=role))


class RegisterPage(MethodView):
    def get(self):
        if not config.REGISTRATION_ENABLED:
            flash("Самостоятельная регистрация отключена", "warning")
            return redirect(url_for("auth.login"))

        form = RegistrationForm()
        is_monk = request.args.get("monk", "").lower() in ("1", "true", "on")
        form.is_monk.data = is_monk
        form.church_rank.choices = (
            CHURCH_RANK_MONK if is_monk else CHURCH_RANK_NON_MONK
        )
        return render_template(
            "admin/auth/register.html",
            form=form,
            CHURCH_RANK_MONK=CHURCH_RANK_MONK,
            CHURCH_RANK_NON_MONK=CHURCH_RANK_NON_MONK,
        )

    @get_session
    def post(self, db_session):
        if not config.REGISTRATION_ENABLED:
            return redirect(url_for("auth.login"))

        form = RegistrationForm()
        form.church_rank.choices = (
            CHURCH_RANK_MONK if form.is_monk.data else CHURCH_RANK_NON_MONK
        )
        if form.validate_on_submit():
            try:
                user = User.create_user(
                    db_session,
                    form.username.data.strip(),
                    form.email.data.strip(),
                    form.password.data, role="researcher",
                )
                user.update_profile(
                    db_session,
                    form.firstname.data.strip(),
                    form.middlename.data.strip() if form.middlename.data else None,
                    form.surname.data.strip(),
                    form.church_rank.data,
                    bool(form.is_monk.data),
                    form.avatar.data, commit=False,
                )
                stage_user_activity(db_session, actor_id=user.id, username=user.username,
                                    target_id=user.id, action="user.register",
                                    description="Самостоятельная регистрация пользователя",
                                    changes={"role": user.role}, ip_address=_client_ip())
                db_session.commit()
                flash("Пользователь создан. Теперь можно войти.", "success")
                return redirect(url_for("auth.login"))
            except ValueError as exc:
                db_session.rollback()
                flash(str(exc), "error")
            except Exception as exc:
                db_session.rollback()
                logger.error("Ошибка регистрации пользователя: %s", type(exc).__name__)
                flash("Не удалось создать пользователя", "error")

        return render_template(
            "admin/auth/register.html",
            form=form,
            CHURCH_RANK_MONK=CHURCH_RANK_MONK,
            CHURCH_RANK_NON_MONK=CHURCH_RANK_NON_MONK,
        ), 400


class LogoutPage(MethodView):
    @get_session
    def post(self, db_session):
        _clear_live_presence(session.get("user_id"))
        session.clear()
        return redirect(url_for("auth.login"))