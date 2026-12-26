import os
import hashlib

from sqlalchemy import JSON, BigInteger, Boolean, CheckConstraint, Column, Integer, String, false, func, or_, select, text
from sqlalchemy.orm import Session, relationship
from werkzeug.security import check_password_hash, generate_password_hash
from email_validator import EmailNotValidError, validate_email

from components.models.article import Article
from database import Base
from setting import config
from utils.image_processor import save_avatar_image


EDITORIAL_ROLES = frozenset({"admin", "editor"})
USER_ROLES = EDITORIAL_ROLES | {"researcher"}


def normalize_role(value):
    """Только явно записанная поддерживаемая роль предоставляет доступ."""
    return value if isinstance(value, str) and value in USER_ROLES else None


def default_user_data():
    return {
        "firstname": None,
        "middlename": None,
        "surname": None,
        "birthdate": None,
        "is_monk": False,
        "church_rank": None,
        "avatar": "/static/uploads/us_avatars/user_default.jpg",
    }


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IS NULL OR role IN ('admin', 'editor', 'researcher')",
                                      name="ck_users_role"),)

    id = Column(Integer, primary_key=True)
    username = Column(String(50), nullable=False, unique=True)
    hash_password = Column(String(255), nullable=False)
    email = Column(String(255), nullable=False, unique=True)
    user_data = Column(JSON, default=default_user_data)
    role = Column(String(10), nullable=True)
    is_blocked = Column(Boolean, nullable=False, default=False, server_default=false())
    must_change_password = Column(Boolean, nullable=False, default=False, server_default=false())
    session_version = Column(BigInteger, nullable=False, default=0, server_default=text("0"))

    articles = relationship("Article", back_populates="author")

    def __repr__(self):
        return f"<User {self.username}>"

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def can_login(self) -> bool:
        return not self.is_blocked and self.role in USER_ROLES

    @property
    def has_access(self) -> bool:
        return self.can_login and not self.must_change_password

    @property
    def can_access_admin(self) -> bool:
        """Login to the private workspace is not editorial authority."""
        return self.has_access and self.role in EDITORIAL_ROLES

    def revoke_sessions(self):
        self.session_version = (self.session_version or 0) + 1

    def replace_password(self, password, *, temporary):
        if not isinstance(password, str) or len(password) < 8:
            raise ValueError("Пароль должен быть не короче 8 символов")
        self.set_password(password)
        self.must_change_password = temporary
        self.revoke_sessions()

    def set_password(self, password):
        self.hash_password = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.hash_password, password)

    @classmethod
    def get_by_username_or_email(cls, db_session: Session, login: str):
        users = db_session.scalars(select(cls).where(
            or_(cls.username == login, cls.email == login)
        ).limit(2)).all()
        # Не выбираем произвольно аккаунт при старом межколоночном совпадении.
        return users[0] if len(users) == 1 else None

    @classmethod
    def login(cls, db_session: Session, login: str):
        return db_session.query(cls).filter(cls.username == login).first()

    @staticmethod
    def _identity_value(field, value):
        if not isinstance(value, str):
            raise ValueError("Укажите логин и Email")
        value = value.strip()
        if field == "username":
            if not 4 <= len(value) <= 50:
                raise ValueError("Проверьте длину логина и Email")
        elif field == "email":
            if not 1 <= len(value) <= 255:
                raise ValueError("Проверьте длину логина и Email")
            try:
                validate_email(value, check_deliverability=False, test_environment=True)
            except EmailNotValidError:
                raise ValueError("Неверный формат Email") from None
        else:
            raise ValueError("Недопустимое поле")
        return value

    @classmethod
    def _identity_values(cls, username, email):
        # И предварительная проверка, и сохранение используют одну нормализацию.
        if not isinstance(username, str) or not isinstance(email, str):
            raise ValueError("Укажите логин и Email")
        return cls._identity_value("username", username), cls._identity_value("email", email)

    @staticmethod
    def _lock_identity_values(db_session, *values):
        # Межколоночный конфликт (логин одного равен email другого) не
        # покрывается существующими двумя UNIQUE. Сериализуем только операции
        # с одинаковыми идентификаторами, в постоянном порядке, до проверки.
        if db_session.get_bind().dialect.name == "postgresql":
            keys = sorted({int.from_bytes(
                hashlib.sha256(("vrn:user-identity:" + value).encode()).digest()[:8],
                byteorder="big", signed=True) for value in values})
            for key in keys:
                db_session.execute(select(func.pg_advisory_xact_lock(key)))

    @classmethod
    def _identity_conflicts(cls, db_session, values, *, exclude_id=None):
        stmt = select(cls.id).where(or_(cls.username.in_(values), cls.email.in_(values)))
        if exclude_id is not None:
            stmt = stmt.where(cls.id != exclude_id)
        return db_session.scalar(stmt.limit(1)) is not None

    @classmethod
    def identity_available(cls, db_session, field, value, *, exclude_id=None):
        """Read-only подсказка. Блокировки и окончательная проверка — при сохранении."""
        value = cls._identity_value(field, value)
        return not cls._identity_conflicts(db_session, (value,), exclude_id=exclude_id)

    @classmethod
    def _ensure_unique_identity(cls, db_session, username, email, *, exclude_id=None):
        if cls._identity_conflicts(db_session, (username, email), exclude_id=exclude_id):
            raise ValueError("Логин или Email уже заняты")

    @staticmethod
    def _lock_admin_lifecycle(db_session):
        # Только изменения аккаунтов администратором; входы и чтение не
        # сериализуются. Единый порядок: общий lock, затем аккаунты по ID.
        if db_session.get_bind().dialect.name == "postgresql":
            key = int.from_bytes(hashlib.sha256(b"vrn:admin-lifecycle").digest()[:8],
                                 byteorder="big", signed=True)
            db_session.execute(select(func.pg_advisory_xact_lock(key)))

    @classmethod
    def _require_other_admin(cls, db_session, user):
        if user.is_admin and user.has_access:
            other = db_session.scalar(select(cls.id).where(
                cls.id != user.id, cls.is_blocked.is_(False),
                cls.must_change_password.is_(False),
                cls.role == "admin").limit(1))
            if other is None:
                raise ValueError("Нельзя лишить доступа последнего активного администратора")

    @classmethod
    def lock_admin_operation(cls, db_session, actor_id, target_id=None):
        """Перечитать администратора и целевой аккаунт под блокировками по ID."""
        cls._lock_admin_lifecycle(db_session)
        ids = {actor_id} if target_id is None else {actor_id, target_id}
        rows = {user.id: user for user in db_session.scalars(
            select(cls).where(cls.id.in_(ids)).order_by(cls.id)
            .with_for_update().execution_options(populate_existing=True)
        )}
        actor = rows.get(actor_id)
        if actor is None or not actor.is_admin or not actor.has_access:
            raise PermissionError("Требуются полномочия администратора")
        if target_id is not None and target_id not in rows:
            raise LookupError("Пользователь не найден")
        return actor, rows.get(target_id)

    @classmethod
    def create_user(
        cls, db_session: Session, username: str, email: str, password: str, *, role="editor", temporary=False
    ):
        username, email = cls._identity_values(username, email)
        if normalize_role(role) is None:
            raise ValueError("Недопустимая роль пользователя")
        if not isinstance(password, str) or len(password) < 8:
            raise ValueError("Пароль должен быть не короче 8 символов")
        cls._lock_identity_values(db_session, username, email)
        cls._ensure_unique_identity(db_session, username, email)

        new_user = cls(
            username=username,
            email=email,
            role=role,
            user_data=default_user_data(),
            must_change_password=temporary,
        )
        new_user.set_password(password)
        db_session.add(new_user)
        db_session.flush()
        return new_user

    @classmethod
    def update_account(cls, db_session, actor_id, target_id, username, email, role, *, with_changes=False):
        actor, user = cls.lock_admin_operation(db_session, actor_id, target_id)
        username, email = cls._identity_values(username, email)
        if normalize_role(role) is None:
            raise ValueError("Недопустимая роль пользователя")
        if user.id == actor.id and role != user.role:
            raise ValueError("Нельзя менять собственную роль")
        if user.user_data is not None and not isinstance(user.user_data, dict):
            raise ValueError("Повреждён профиль: требуется ручная проверка")
        cls._lock_identity_values(db_session, user.username, user.email, username, email)
        cls._ensure_unique_identity(db_session, username, email, exclude_id=user.id)
        changes = {
            "username_changed": user.username != username,
            "email_changed": user.email != email,
            "role_before": user.role,
            "role_after": role,
        }
        actor_username = actor.username
        if user.role != role:
            if user.is_admin:
                cls._require_other_admin(db_session, user)
            user.revoke_sessions()
        user.username, user.email = username, email
        user.role = role
        db_session.flush()
        return (user, actor_username, changes) if with_changes else user

    @classmethod
    def set_blocked(cls, db_session, actor_id, target_id, blocked):
        actor, user = cls.lock_admin_operation(db_session, actor_id, target_id)
        if blocked and actor.id == user.id:
            raise ValueError("Нельзя заблокировать свой аккаунт")
        changed = user.is_blocked != blocked
        if changed:
            if blocked:
                cls._require_other_admin(db_session, user)
            user.is_blocked = blocked
            user.revoke_sessions()
        db_session.flush()
        return changed

    @classmethod
    def reset_temporary_password(cls, db_session, actor_id, target_id, password):
        actor, user = cls.lock_admin_operation(db_session, actor_id, target_id)
        if user.check_password(password):
            raise ValueError("Временный пароль должен отличаться от прежнего")
        cls._require_other_admin(db_session, user)
        user.replace_password(password, temporary=True)
        db_session.flush()
        return actor.id == user.id

    def update_profile(
        self,
        db_session: Session,
        firstname: str,
        middlename: str,
        surname: str,
        church_rank: str,
        is_monk: bool,
        avatar=None,
        *, commit=True,
    ):
        if self.user_data is not None and not isinstance(self.user_data, dict):
            raise ValueError("Повреждён профиль: требуется ручная проверка")
        data = dict(self.user_data or default_user_data())
        data.update(
            {
                "firstname": firstname,
                "middlename": middlename,
                "surname": surname,
                "church_rank": church_rank,
                "is_monk": is_monk,
            }
        )

        old_avatar = data.get("avatar")
        if avatar and avatar.filename:
            filename = save_avatar_image(avatar)
            data["avatar"] = config.AVATAR_DIR + filename

            old_name = os.path.basename(old_avatar or "")
            if old_avatar and old_name != "user_default.jpg":
                old_path = os.path.join(config.FULL_AVATARS_PATH, old_name)
                try:
                    if os.path.isfile(old_path):
                        os.remove(old_path)
                except OSError:
                    pass

        self.user_data = data
        db_session.add(self)
        if commit:
            db_session.commit()
        else:
            db_session.flush()

    @classmethod
    def get_users(cls, db_session: Session, page=1, per_page=10, sort="id", order="asc", *, query=None, role=None):
        page = max(1, page)
        per_page = min(max(1, per_page), 100)
        offset = (page - 1) * per_page

        users_query = db_session.query(cls)
        if query:
            query = str(query).strip()[:100]
            pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            columns = (cls.username, cls.email, *(cls.user_data[key].as_string()
                       for key in ("firstname", "surname", "middlename")))
            users_query = users_query.filter(or_(*(column.ilike(pattern, escape="\\") for column in columns)))
        if normalize_role(role) is not None:
            users_query = users_query.filter(cls.role == role)
        elif role == "unassigned":
            users_query = users_query.filter(cls.role.is_(None))
        if sort == "username":
            sort_column = cls.username
        else:
            sort_column = cls.id
        users_query = users_query.order_by(
            sort_column.asc() if order == "asc" else sort_column.desc()
        )

        total = users_query.count()
        users = users_query.limit(per_page).offset(offset).all()
        pages = (total + per_page - 1) // per_page
        return users, pages

    @classmethod
    def get_user(cls, db_session: Session, user_id):
        return db_session.get(cls, user_id)
