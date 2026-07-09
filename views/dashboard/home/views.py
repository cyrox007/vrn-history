from flask import flash, redirect, render_template, request, url_for, session
from flask.views import MethodView
from numpy import cos, radians, sin
from sqlalchemy import func

from components.forms.login import CHURCH_RANK_MONK, CHURCH_RANK_NON_MONK, LoginForm, RegistrationForm
from components.models.article import Article, ArticleView
from components.models.user import User
from components.decorators.db import get_session
from components.decorators.auth import login_required

class DashboardPage(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session=None):
        # Все данные получаем через методы модели
        top_articles = ArticleView.top_articles(db_session)
        device_stats = ArticleView.device_stats(db_session)
        daily_views = ArticleView.daily_views(db_session, days=7)
        heatmap_data = ArticleView.hourly_activity(db_session, days=7)
        engagement_stats = ArticleView.engagement_stats(db_session, limit=10)
        quality_stats = Article.content_quality_stats(db_session)
        problematic_articles = Article.get_problematic_articles(db_session)

        return render_template(
            'admin/home/dashboard.html',
            current_user=current_user,
            top_articles=top_articles,
            device_stats=device_stats,
            daily_views=daily_views,
            heatmap_data=heatmap_data,
            engagement_stats=engagement_stats,
            quality_stats=quality_stats,
            problematic_articles=problematic_articles
        )


class LoginPage(MethodView):
    def get(self):
        form = LoginForm()
        return render_template('admin/auth/login.html', form=form)
    
    @get_session
    def post(self, db_session):
        form = LoginForm()

        try:
            if form.validate_on_submit():
                login_input = form.username_or_email.data
                password = form.password.data

                user = db_session.query(User).filter(
                    (User.username == login_input) | (User.email == login_input)
                ).first()
                
                if user and user.check_password(password):
                    session['user_id'] = user.id
                    next_page = request.args.get('next') or url_for('admin.dashboard')
                    return redirect(next_page)

                flash('Неверные имя пользователя или пароль')

            return render_template('admin/auth/login.html', form=form)

        except Exception as e:
            db_session.rollback()
            flash(f'Произошла внутренняя ошибка {e}')
            return render_template('admin/auth/login.html', form=form), 500
    
class RegisterPage(MethodView):
    registration_enabled = True

    def get(self):
        if not self.registration_enabled:
            flash("Регистрация временно отключена")
            return redirect(url_for('auth.login'))

        form = RegistrationForm()

        # Установка начальных значений
        is_monk = request.args.get('monk') or False
        form.is_monk.data = bool(is_monk)

        # Устанавливаем значения для church_rank
        if is_monk:
            form.church_rank.choices = CHURCH_RANK_MONK
        else:
            form.church_rank.choices = CHURCH_RANK_NON_MONK

        return render_template(
            'admin/auth/register.html', 
            form=form,
            CHURCH_RANK_MONK=CHURCH_RANK_MONK,
            CHURCH_RANK_NON_MONK=CHURCH_RANK_NON_MONK
        )
    
    @get_session
    def post(self, db_session):
        form = RegistrationForm()

        is_monk = bool(form.is_monk.data)  # ← важно преобразовать к bool
        form.church_rank.choices = CHURCH_RANK_MONK if is_monk else CHURCH_RANK_NON_MONK

        if form.validate_on_submit():
            username = form.username.data
            email = form.email.data
            password = form.password.data
            firstname = form.firstname.data
            middlename = form.middlename.data
            surname = form.surname.data
            church_rank = form.church_rank.data
            is_monk = form.is_monk.data
            avatar = form.avatar.data
            
            try:
                # Создаём пользователя
                user = User.create_user(db_session, username, email, password)

                # Обновляем профиль
                user.update_profile(db_session, firstname, middlename, surname, church_rank, is_monk, avatar)

                flash("Вы успешно зарегистрировались!")
                return redirect(url_for('auth.login'))

            except ValueError as ve:
                flash(str(ve))
            except Exception as e:
                db_session.rollback()
                flash(f"Произошла ошибка при регистрации")

        return render_template(
            'auth/register.html',
            form=form,
            CHURCH_RANK_MONK=CHURCH_RANK_MONK,
            CHURCH_RANK_NON_MONK=CHURCH_RANK_NON_MONK
        )
    
class LogoutPage(MethodView):
    def get(self):
        session.clear()
        return redirect(url_for('auth.login'))