import os
from flask import abort, current_app, flash, g, redirect, render_template, request, session, url_for
from flask.views import MethodView

from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.forms.login import CHURCH_RANK_MONK, CHURCH_RANK_NON_MONK, AdminAccountForm, AdminUserCreateForm
from components.forms.profileEdit import PasswordForm, ProfileForm
from components.models.user import User, USER_ROLES

from services.admin_audit import stage_user_activity
from services.admin_audit_hooks import _client_ip
from setting import config
from utils.image_processor import save_avatar_image


class DashboardUserList(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session):
        page = max(1, request.args.get('page', default=1, type=int))
        per_page = min(100, max(1, request.args.get('per_page', default=10, type=int)))
        sort = request.args.get('sort', default='id')
        sort = sort if sort in ('id', 'username') else 'id'
        order = request.args.get('order', default='asc')
        order = order if order in ('asc', 'desc') else 'asc'

        query = (request.args.get('q') or '').strip()[:100]
        role_filter = request.args.get('role') or ''
        if role_filter not in (*USER_ROLES, 'unassigned'):
            role_filter = ''

        users, total_page = User.get_users(
            db_session=db_session,
            page=page,
            per_page=per_page,
            sort=sort,
            order=order,
            query=query or None,
            role=role_filter or None,
        )

        return render_template(
            'admin/users/index.html',
            current_user=current_user,
            users=users,
            pages=total_page,
            page=page,
            per_page=per_page,
            sort=sort,
            order=order,
            query=query,
            role_filter=role_filter,
        )


class DashboardUserCreate(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session):
        form = AdminUserCreateForm()
        form.church_rank.choices = CHURCH_RANK_NON_MONK
        return self._render(current_user, form)

    @staticmethod
    def _render(current_user, form, status=200):
        return render_template('admin/users/create.html', current_user=current_user, form=form,
                               CHURCH_RANK_NON_MONK=CHURCH_RANK_NON_MONK,
                               CHURCH_RANK_MONK=CHURCH_RANK_MONK), status

    @admin_required
    @get_session
    def post(self, current_user, db_session):
        form = AdminUserCreateForm()
        form.church_rank.choices = CHURCH_RANK_MONK if form.is_monk.data else CHURCH_RANK_NON_MONK
        if not form.validate_on_submit():
            return self._render(current_user, form, 400)
        try:
            actor, _ = User.lock_admin_operation(db_session, current_user.id)
            user = User.create_user(db_session, form.username.data, form.email.data, form.password.data,
                                    role=form.role.data, temporary=True)
            # Создание и профиль — одна транзакция. Аватар, если требуется,
            # добавляется штатным редактором после создания аккаунта.
            user.update_profile(db_session, form.firstname.data.strip(),
                                form.middlename.data.strip() if form.middlename.data else None,
                                form.surname.data.strip(), form.church_rank.data or None,
                                bool(form.is_monk.data), commit=False)
            user_id = user.id
            stage_user_activity(db_session, actor_id=actor.id, username=actor.username,
                                target_id=user_id, action="user.create",
                                description="Создание пользователя",
                                changes={"role": user.role}, ip_address=_client_ip())
            db_session.commit()
        except PermissionError:
            db_session.rollback()
            abort(403)
        except ValueError as exc:
            db_session.rollback()
            flash(str(exc), 'error')
            return self._render(current_user, form, 400)
        except IntegrityError:
            db_session.rollback()
            flash('Логин или Email уже заняты', 'error')
            return self._render(current_user, form, 409)
        except SQLAlchemyError as exc:
            db_session.rollback()
            current_app.logger.error('Не удалось создать пользователя: %s', type(exc).__name__)
            flash('Не удалось создать пользователя.', 'error')
            return self._render(current_user, form, 500)
        flash('Пользователь создан.', 'success')
        return redirect(url_for('admin.user_edit', user_id=user_id))


class DashboardUserAccount(MethodView):
    @admin_required
    @get_session
    def post(self, current_user, db_session, user_id):
        form = AdminAccountForm(prefix='account-')
        if not form.validate_on_submit():
            for field, errors in form.errors.items():
                for error in errors:
                    flash(error, 'error')
            return redirect(url_for('admin.user_edit', user_id=user_id))
        try:
            _, actor_username, changes = User.update_account(
                db_session, current_user.id, user_id, form.username.data,
                form.email.data, form.role.data, with_changes=True)
            role_changed = changes["role_before"] != changes["role_after"]
            if changes["username_changed"] or changes["email_changed"]:
                stage_user_activity(db_session, actor_id=current_user.id, username=actor_username,
                                    target_id=user_id, action="user.update",
                                    description="Изменение параметров входа",
                                    changes={key: changes[key] for key in ("username_changed", "email_changed")},
                                    ip_address=_client_ip())
            if role_changed:
                stage_user_activity(db_session, actor_id=current_user.id, username=actor_username,
                                    target_id=user_id, action="user.role",
                                    description="Изменение роли пользователя",
                                    changes={key: changes[key] for key in ("role_before", "role_after")},
                                    revoke=True, ip_address=_client_ip())
            db_session.commit()
            flash('Параметры входа сохранены.', 'success')
        except PermissionError:
            db_session.rollback()
            abort(403)
        except LookupError:
            db_session.rollback()
            abort(404)
        except ValueError as exc:
            db_session.rollback()
            flash(str(exc), 'error')
        except IntegrityError:
            db_session.rollback()
            flash('Логин или Email уже заняты', 'error')
        except SQLAlchemyError as exc:
            db_session.rollback()
            current_app.logger.error('Не удалось изменить параметры входа: %s', type(exc).__name__)
            abort(500)
        return redirect(url_for('admin.user_edit', user_id=user_id))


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

        profile_form = ProfileForm()
        user_data = user.user_data if isinstance(user.user_data, dict) else {}

        profile_form.firstname.data = user_data.get("firstname")
        profile_form.middlename.data = user_data.get("middlename")
        profile_form.surname.data = user_data.get("surname")
        profile_form.is_monk.data = user_data.get("is_monk", False)
        profile_form.church_rank.data = user_data.get("church_rank")
        password_form = PasswordForm()
        account_form = AdminAccountForm(prefix='account-', data={'username': user.username, 'email': user.email,
                                             'role': user.role or ''})

        return render_template(
            'admin/users/edit.html',
            current_user=current_user,
            user=user,
            form=profile_form,
            password_form=password_form,
            account_form=account_form,
            CHURCH_RANK_NON_MONK=CHURCH_RANK_NON_MONK,
            CHURCH_RANK_MONK=CHURCH_RANK_MONK
        )

    @admin_required
    @get_session
    def post(self, current_user, db_session, user_id):
        # Профиль хранит роль в том же JSON: перечитываем под общей
        # блокировкой, чтобы сохранение ФИО не перезаписало новую роль.
        try:
            _, user = User.lock_admin_operation(db_session, current_user.id, user_id)
        except PermissionError:
            db_session.rollback()
            abort(403)
        except LookupError:
            db_session.rollback()
            abort(404)

        is_monk = 'is_monk' in request.form
        choices = CHURCH_RANK_MONK if is_monk else CHURCH_RANK_NON_MONK

        # FlaskForm без явного formdata подхватывает и request.form, и request.files.
        form = ProfileForm()
        form.church_rank.choices = choices

        if form.validate_on_submit():
            if user.user_data is not None and not isinstance(user.user_data, dict):
                flash("Повреждён профиль: требуется ручная проверка.", "error")
                return redirect(url_for("admin.user_edit", user_id=user_id))
            user_data = dict(user.user_data or {})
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

            user.user_data = user_data
            flag_modified(user, "user_data")

            try:
                db_session.add(user)
                db_session.commit()
                g.admin_audit_committed = True
                flash('Данные пользователя сохранены.', 'success')
            except Exception:
                db_session.rollback()
                current_app.logger.exception('Ошибка сохранения пользователя')
                flash('Ошибка при сохранении данных.', 'error')
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    flash(f'{field}: {error}', 'error')

        return redirect(url_for('admin.user_edit', user_id=user_id))


class DashboardUserChangePassword(MethodView):
    @admin_required
    @get_session
    def post(self, current_user, db_session, user_id):
        form = PasswordForm()
        if not form.validate_on_submit():
            for field, errors in form.errors.items():
                for error in errors:
                    flash(f'{field}: {error}', 'error')
            return redirect(url_for('admin.user_edit', user_id=user_id))
        try:
            own = User.reset_temporary_password(db_session, current_user.id, user_id, form.password.data)
            stage_user_activity(db_session, actor_id=current_user.id, username=current_user.username,
                                target_id=user_id, action="user.password",
                                description="Установка временного пароля",
                                changes={"temporary": True}, revoke=True, ip_address=_client_ip())
            db_session.commit()
        except PermissionError:
            db_session.rollback()
            abort(403)
        except LookupError:
            db_session.rollback()
            abort(404)
        except ValueError as exc:
            db_session.rollback()
            flash(str(exc), 'error')
            return redirect(url_for('admin.user_edit', user_id=user_id))
        except SQLAlchemyError as exc:
            db_session.rollback()
            current_app.logger.error('Не удалось сбросить пароль: %s', type(exc).__name__)
            abort(500)
        if own:
            session.clear()
            flash('Временный пароль установлен. Войдите заново.', 'success')
            return redirect(url_for('auth.login'))
        flash('Временный пароль установлен. При входе требуется смена пароля.', 'success')
        return redirect(url_for('admin.user_edit', user_id=user_id))


class DashboardUserStatus(MethodView):
    blocked = True

    @admin_required
    @get_session
    def post(self, current_user, db_session, user_id):
        try:
            changed = User.set_blocked(db_session, current_user.id, user_id, self.blocked)
            if changed:
                stage_user_activity(db_session, actor_id=current_user.id, username=current_user.username,
                                    target_id=user_id,
                                    action="user.block" if self.blocked else "user.unblock",
                                    description="Блокировка пользователя" if self.blocked else "Разблокировка пользователя",
                                    revoke=True, ip_address=_client_ip())
            db_session.commit()
            flash('Пользователь заблокирован.' if self.blocked else 'Пользователь разблокирован.', 'success')
        except PermissionError:
            db_session.rollback()
            abort(403)
        except LookupError:
            db_session.rollback()
            abort(404)
        except ValueError as exc:
            db_session.rollback()
            flash(str(exc), 'error')
        except SQLAlchemyError as exc:
            db_session.rollback()
            current_app.logger.error('Не удалось изменить состояние аккаунта: %s', type(exc).__name__)
            abort(500)
        return redirect(url_for('admin.user_edit', user_id=user_id))


class DashboardUserUnblock(DashboardUserStatus):
    blocked = False
