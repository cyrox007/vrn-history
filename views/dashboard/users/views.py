import os
from threading import Lock
from time import time
from flask import abort, current_app, flash, g, jsonify, redirect, render_template, request, session, url_for
from flask.views import MethodView

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.datastructures import MultiDict

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.forms.login import CHURCH_RANK_MONK, CHURCH_RANK_NON_MONK, AccountIdentityForm, AdminAccountForm, AdminUserCreateForm
from components.forms.profileEdit import PasswordForm, ProfileForm
from components.models.user import User, USER_ROLES

from services.admin_audit import stage_user_activity
from services.admin_audit_hooks import _client_ip
from setting import cache, config
from utils.image_processor import save_avatar_image


# Одна квота на администратора для обеих форм и обоих полей.
_IDENTITY_CHECK_LIMIT = 60
_IDENTITY_CHECK_WINDOW = 60
_identity_check_local_lock = Lock()


def _identity_check_quota(actor_id):
    bucket = int(time()) // _IDENTITY_CHECK_WINDOW
    key = f"user-identity-check:{actor_id}:{bucket}"
    if current_app.config.get("CACHE_TYPE") == "RedisCache":
        # Атомарный счётчик для всех workers. Ключ содержит только ID
        # администратора и номер окна, но не введённые данные.
        prefix = current_app.config.get("CACHE_KEY_PREFIX", config.CACHE_KEY_PREFIX)
        with config.redis.pipeline(transaction=True) as pipe:
            pipe.incr(prefix + key)
            pipe.expire(prefix + key, _IDENTITY_CHECK_WINDOW * 2)
            count, _ = pipe.execute()
    else:
        # SimpleCache в локальном режиме: ограничение в одном процессе.
        with _identity_check_local_lock:
            count = int(cache.get(key) or 0) + 1
            if not cache.set(key, count, timeout=_IDENTITY_CHECK_WINDOW * 2):
                raise RuntimeError("Счётчик недоступен")
    return count <= _IDENTITY_CHECK_LIMIT


class DashboardUserIdentityCheck(MethodView):
    @admin_required
    @get_session
    def post(self, current_user, db_session, user_id=None):
        def answer(payload, status=200):
            response = jsonify(payload)
            response.status_code = status
            response.headers["Cache-Control"] = "private, no-store"
            return response

        try:
            allowed = _identity_check_quota(current_user.id)
        except Exception as exc:
            # Предварительная подсказка не должна обходить квоту при отказе
            # Redis. Обычное сохранение остаётся независимым от этой проверки.
            current_app.logger.warning("Проверка логина и Email недоступна: %s", type(exc).__name__)
            return answer({"state": "unavailable"}, 503)
        if not allowed:
            response = answer({"state": "unavailable"}, 429)
            response.headers["Retry-After"] = str(_IDENTITY_CHECK_WINDOW)
            return response

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or set(payload) != {"field", "value"}:
            return answer({"state": "invalid"}, 400)
        field_name, value = payload["field"], payload["value"]
        if field_name not in ("username", "email") or not isinstance(value, str) or len(value) > 255:
            return answer({"state": "invalid"}, 400)

        try:
            if user_id is not None and db_session.scalar(select(User.id).where(User.id == user_id)) is None:
                return answer({"state": "unavailable"}, 404)

            # Глобальный Flask-WTF CSRF уже проверил POST. Здесь валидируем
            # только запрошенное поле теми же правилами, что и полная форма.
            form = AccountIdentityForm(formdata=MultiDict({field_name: value}))
            field = form[field_name]
            if not field.validate(form):
                return answer({"state": "invalid", "message": field.errors[0]}, 422)
            available = User.identity_available(
                db_session, field_name, field.data, exclude_id=user_id
            )
            state = "available" if available else "occupied"
            return answer({"state": state})
        except ValueError as exc:
            return answer({"state": "invalid", "message": str(exc)}, 422)
        except SQLAlchemyError as exc:
            db_session.rollback()
            current_app.logger.warning("Не удалось проверить логин или Email: %s", type(exc).__name__)
            return answer({"state": "unavailable"}, 503)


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
