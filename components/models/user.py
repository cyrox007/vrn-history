import os

from sqlalchemy import JSON, Column, Integer, String, or_
from sqlalchemy.orm import Session, relationship
from werkzeug.security import check_password_hash, generate_password_hash

from components.models.article import Article
from database import Base
from setting import config
from utils.image_processor import save_avatar_image


def default_user_data():
    return {
        "firstname": None,
        "middlename": None,
        "surname": None,
        "birthdate": None,
        "is_monk": False,
        "church_rank": None,
        "avatar": "/static/uploads/us_avatars/user_default.jpg",
        "role": "editor",
    }


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    username = Column(String(50), nullable=False, unique=True)
    hash_password = Column(String(255), nullable=False)
    email = Column(String(255), nullable=False, unique=True)
    user_data = Column(JSON, default=default_user_data)

    articles = relationship("Article", back_populates="author")

    def __repr__(self):
        return f"<User {self.username}>"

    @property
    def role(self) -> str:
        # Существующие аккаунты были созданы до появления ролей и считаются
        # администраторами. Все новые аккаунты создаются редакторами.
        return (self.user_data or {}).get("role", "admin")

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def set_password(self, password):
        self.hash_password = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.hash_password, password)

    @classmethod
    def get_by_username_or_email(cls, db_session: Session, login: str):
        return db_session.query(cls).filter(
            or_(cls.username == login, cls.email == login)
        ).first()

    @classmethod
    def login(cls, db_session: Session, login: str):
        return db_session.query(cls).filter(cls.username == login).first()

    @classmethod
    def create_user(
        cls, db_session: Session, username: str, email: str, password: str
    ):
        duplicate = db_session.query(cls).filter(
            or_(cls.username == username, cls.email == email)
        ).first()
        if duplicate:
            raise ValueError("Логин или Email уже заняты")

        new_user = cls(
            username=username,
            email=email,
            user_data=default_user_data(),
        )
        new_user.set_password(password)
        db_session.add(new_user)
        db_session.flush()
        return new_user

    def update_profile(
        self,
        db_session: Session,
        firstname: str,
        middlename: str,
        surname: str,
        church_rank: str,
        is_monk: bool,
        avatar=None,
    ):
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
        data.setdefault("role", "admin" if self.id else "editor")

        old_avatar = data.get("avatar")
        if avatar and avatar.filename:
            filename = save_avatar_image(avatar)
            data["avatar"] = config.AVATAR_DIR + filename

            default_avatar = config.AVATAR_DIR + "user_default.jpg"
            if old_avatar and old_avatar != default_avatar:
                old_name = os.path.basename(old_avatar)
                old_path = os.path.join(config.FULL_AVATARS_PATH, old_name)
                try:
                    if os.path.isfile(old_path):
                        os.remove(old_path)
                except OSError:
                    pass

        self.user_data = data
        db_session.add(self)
        db_session.commit()

    @classmethod
    def get_users(cls, db_session: Session, page=1, per_page=10, sort="id", order="asc"):
        page = max(1, page)
        per_page = min(max(1, per_page), 100)
        offset = (page - 1) * per_page

        users_query = db_session.query(cls)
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
