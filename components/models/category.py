from sqlalchemy import Column, Integer, String, Text, ForeignKey
from sqlalchemy.orm import Session, relationship

from database import Base

class Category(Base):
    __tablename__ = 'categories'

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    slug = Column(String(120), unique=True, nullable=False)
    description = Column(Text, nullable=True)
    
    # Рекурсивная связь: ссылка на самого себя
    parent_id = Column(Integer, ForeignKey('categories.id'), nullable=True)
    parent = relationship("Category", remote_side=[id], backref="children")

    articles = relationship("Article", back_populates="category")

    def __repr__(self):
        return f"<Category {self.id}>"
    
    @classmethod
    def insert_category(cls, db_session: Session, **kwargs):
        category = cls(**kwargs)

        try:
            db_session.add(category)
            db_session.commit()
            return category
        except Exception as e:
            db_session.rollback()
            print(f"Ошибка: {e}")
            return None