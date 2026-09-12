import os
from flask import abort, current_app, flash, redirect, render_template, request, url_for
from flask.views import MethodView

from sqlalchemy.orm.attributes import flag_modified

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.forms.login import CHURCH_RANK_MONK, CHURCH_RANK_NON_MONK
from components.forms.profileEdit import PasswordForm, ProfileForm
from components.models.user import User

from setting import config
from utils.image_processor import save_avatar_image

class DashboardUserList(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session):
        page = request.args.get('page', default=1, type=int)
        per_page = request.args.get('per_page', default=10, type=int)
        sort = request.args.get('sort', default='id')
        order = request.args.get('order', default='asc')

        users, total_page = User.get_users(
            db_session=db_session, 
            page=page, 
            per_page=per_page,
            sort=sort,
            order=order
        )

        return render_template(
            'admin/users/index.html',
            current_user=current_user,
            users=users,
            pages=total_page
        )
    

class DashboardUserEdit(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session, user_id):
        user = User.get_user(
            db_session=db_session, 
            user_id=user_id
        )

        if not user:
            abort(404)

        profile_form = ProfileForm()  # заполняем данными
        user_data = user.user_data or {}

        profile_form.firstname.data = user_data.get("firstname")
        profile_form.middlename.data = user_data.get("middlename")
        profile_form.surname.data = user_data.get("surname")
        profile_form.is_monk.data = user_data.get("is_monk", False)
        profile_form.church_rank.data = user_data.get("church_rank")
        password_form = PasswordForm()

        return render_template(
            'admin/users/edit.html',
            current_user=current_user,
            user=user,
            form=profile_form,
            password_form=password_form,
            CHURCH_RANK_NON_MONK=CHURCH_RANK_NON_MONK,
            CHURCH_RANK_MONK=CHURCH_RANK_MONK
        )
    
    @admin_required
    @get_session
    def post(self, current_user, db_session, user_id):
        user = User.get_user(db_session=db_session, user_id=user_id)
        if not user:
            abort(404)

        # Получаем данные формы
        is_monk = 'is_monk' in request.form  # Проверяем, был ли чекбокс отправлен

        # Динамически устанавливаем choices
        if is_monk:
            choices = CHURCH_RANK_MONK
        else:
            choices = CHURCH_RANK_NON_MONK

        # Инициализируем формы
        form = ProfileForm(request.form)
        form.church_rank.choices = choices

        # --- ОБРАБОТКА ОСНОВНОЙ ФОРМЫ ---
        if form.validate_on_submit():
            # 2. Подготовка user_data
            user_data = user.user_data or {}

            # 3. Обновляем поля профиля
            user_data.update({
                "firstname": form.firstname.data.strip(),
                "middlename": form.middlename.data.strip() if form.middlename.data else None,
                "surname": form.surname.data.strip(),
                "is_monk": form.is_monk.data,
                "church_rank": form.church_rank.data if form.church_rank.data else None,
            })

            if form.avatar.data and form.avatar.data.filename:
                try:
                    filename = save_avatar_image(form.avatar.data)
                except ValueError as exc:
                    flash(str(exc), "error")
                    return redirect(url_for("admin.user_edit", user_id=user_id))

                old_avatar = user_data.get("avatar")
                user_data["avatar"] = config.AVATAR_DIR + filename

                old_name = os.path.basename(old_avatar or "")
                if old_avatar and old_name != "user_default.jpg":
                    old_path = os.path.join(config.FULL_AVATARS_PATH, old_name)
                    if os.path.isfile(old_path):
                        try:
                            os.remove(old_path)
                        except OSError:
                            pass

            # 5. Сохраняем в БД
            user.user_data = user_data
            flag_modified(user, "user_data")
            
            try:
                db_session.add(user)
                db_session.commit()
            except Exception as ex:
                db_session.rollback()
                current_app.logger.exception('Ошибка сохранения пользователя')
                flash('Ошибка при сохранении данных.', 'error')

        else:
            for field, errors in form.errors.items():
                for e in errors:
                    flash(f'{field}: {e}', 'error')

        # --- ПЕРЕНАПРАВЛЕНИЕ ---
        return redirect(url_for('admin.user_edit', user_id=user_id))

class DashboardUserChangePassword(MethodView):
    @admin_required
    @get_session
    def post(self, current_user, db_session, user_id):
        user = User.get_user(db_session=db_session, user_id=user_id)
        if not user:
            abort(404)

        form = PasswordForm()
        if form.validate_on_submit():
            # Устанавливаем новый пароль
            user.set_password(form.password.data)
            db_session.commit()

            flash('Пароль успешно изменён.', 'success')
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    flash(f'{field}: {error}', 'error')

        return redirect(url_for('admin.user_edit', user_id=user_id))
    

class DashboardUserDelete(MethodView):
    @admin_required
    @get_session
    def post(self, current_user, db_session, user_id):
        # Проверяем, не пытается ли пользователь удалить сам себя
        if current_user.id == user_id:
            flash('Нельзя удалить свой собственный аккаунт.', 'error')
            return redirect(url_for('admin.users_list'))

        # Находим пользователя
        user = User.get_user(db_session=db_session, user_id=user_id)
        if not user:
            abort(404)

        try:
            # Удаляем пользователя
            db_session.delete(user)
            db_session.commit()
            flash(f'Пользователь "{user.username}" успешно удалён.', 'success')
        except Exception as e:
            db_session.rollback()
            flash('Ошибка при удалении пользователя.', 'error')
            # Логируй ошибку: logger.error(e)

        return redirect(url_for('admin.users_list'))
    