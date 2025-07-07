from sqlalchemy import Column, ForeignKey, Integer, String, Table
from sqlalchemy.orm import Session, relationship

from database import Base
from components.models.associations import article_tags

class Tag(Base):
    __tablename__ = 'tags'

    id = Column(Integer, primary_key=True)
    name = Column(String(50), unique=True, nullable=False)
    slug = Column(String(60), unique=True, nullable=False)

    articles = relationship("Article", secondary=article_tags, back_populates="tags")


    def __repr__(self):
        return f"<Tag {self.id}>"
    
    @classmethod
    def insert_tag(cls, db_session: Session, **kwargs):
        tag = cls(**kwargs)

        try:
            db_session.add(tag)
            db_session.commit()
            return tag
        except Exception as e:
            print(f"Ошибка добавления нового тега: {e}")
            db_session.rollback()
            return None