import os

from flask_login import UserMixin
from sqlalchemy import JSON, Column, Integer, String
from sqlalchemy.orm import Session
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

from setting import config

from database import Base

class User(UserMixin, Base):
    __tablename__ = 'user'

    id = Column(Integer, primary_key=True)
    username = Column(String(50), nullable=False, unique=True)
    hash_password = Column(String(255), nullable=False)
    email = Column(String(255), nullable=False, unique=True)

    # JSON-поле вместо отдельной таблицы Profile
    user_data = Column(JSON, default={
        "firstname": None,
        "surname": None,
        "age": None,
        "is_active": True,
        "avatar": "/uploads/us_avatars/user_default.jpg"
    })

    def __repr__(self):
        return f"<User {self.username}>"

    @property
    def is_active(self):
        return self.user_data.get("is_active", False)

    @property
    def is_authenticated(self):
        return True

    @property
    def is_anonymous(self):
        return False

    def get_id(self):
        return str(self.id)

    def set_password(self, password):
        self.hash_password = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.hash_password, password)
    
    @classmethod
    def get_by_username_or_email(cls, db_session: Session, login: str):
        return db_session.query(User).filter(
            (User.username == login) | (User.email == login)
        ).first()
    
    @classmethod
    def login(cls, db_session: Session, login):
        return db_session.query(User).filter(
            User.username == login
        ).first()


    @classmethod
    def create_user(cls, db_session: Session, username: str, email: str, password: str):
        if cls.get_by_username_or_email(db_session, username or email):
            raise ValueError("Логин или Email уже заняты")

        new_user = User(username=username, email=email)
        new_user.set_password(password)
        db_session.add(new_user)
        db_session.flush()  # Чтобы получить ID нового пользователя
        return new_user

    def update_profile(self, db_session: Session, firstname: str, middlename: str, surname: str, church_rank: str, is_monk: bool, avatar=None):
        data = self.user_data or {}

        data.update({
            "firstname": firstname,
            "middlename": middlename,
            "surname": surname,
            "church_rank": church_rank,
            "is_monk": is_monk
        })

        # Обработка аватара
        old_avatar = data.get('avatar')
        if avatar and avatar.filename:
            filename = secure_filename(avatar.filename)
            avatar.save(os.path.join(config.FULL_AVATARS_PATH, filename))
            data["avatar"] = config.AVATAR_DIR + filename

            # Удаление старого аватара
            if old_avatar and old_avatar != config.AVATAR_DIR + 'user_default.jpg':
                old_avatar_path = old_avatar.split('/')[-1]
                try:
                    os.remove(os.path.join(config.FULL_AVATARS_PATH, old_avatar_path))
                except Exception as e:
                    print(f"Ошибка удаления файла: {e}")

        self.user_data = data
        db_session.add(self)
        db_session.commit()

