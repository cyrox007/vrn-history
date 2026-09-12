import logging
from sqlalchemy import Column, Integer, String, Text, ForeignKey, Index
from sqlalchemy.orm import Session, relationship

from database import Base

logger = logging.getLogger(__name__)

class Category(Base):
    __tablename__ = 'categories'
    __table_args__ = (Index('ix_categories_parent_name_id', 'parent_id', 'name', 'id'),)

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
    
    # --- CRUD операции ---
    @classmethod
    def insert_category(cls, db_session: Session, **kwargs):
        if kwargs.get('parent_id') is not None:
            parent = db_session.query(cls).filter(cls.id == kwargs['parent_id']).first()
            if not parent:
                logger.warning("Попытка создать категорию с несуществующим parent_id")
                return None
            
        category = cls(**kwargs)
        
        try:
            db_session.add(category)
            db_session.commit()
            db_session.refresh(category)
            return category
        except Exception as e:
            db_session.rollback()
            logger.error(f"Ошибка при создании категории: {e}")
            return None

    @classmethod
    def update_category(cls, db_session: Session, category_id: int, **kwargs):
        category = db_session.get(cls, category_id)
        if not category:
            return None
        for key, value in kwargs.items():
            setattr(category, key, value)
        try:
            db_session.commit()
            db_session.refresh(category)
            return category
        except Exception as e:
            db_session.rollback()
            logger.error(f"Ошибка при обновлении категории: {e}")
            return None

    @classmethod
    def delete_category(cls, db_session: Session, category_id: int):
        category = db_session.get(cls, category_id)
        if not category:
            return False
        if len(category.children) > 0:
            logger.warning("Невозможно удалить категорию: есть подкатегории")
            return False
        try:
            db_session.delete(category)
            db_session.commit()
            return True
        except Exception as e:
            db_session.rollback()
            logger.error(f"Ошибка при удалении категории: {e}")
            return False

    # --- Получение данных ---
    @classmethod
    def get_all(cls, db_session: Session):
        return db_session.query(cls).order_by(cls.name.asc(), cls.id.asc()).all()

    # --- Дерево категорий ---
    @classmethod
    def build_tree(cls, categories, parent_id=None):
        """Build once by parent ID instead of scanning every category per node."""
        by_parent = {}
        for category in categories:
            by_parent.setdefault(category.parent_id, []).append(category)
        visited = set()

        def build(current_parent):
            nodes = []
            for category in by_parent.get(current_parent, []):
                if category.id in visited:
                    continue
                visited.add(category.id)
                nodes.append({'category': category, 'children': build(category.id)})
            return nodes

        return build(parent_id)

    @classmethod
    def get_all_with_tree(cls, db_session):
        categories = cls.get_all(db_session)
        return cls.build_tree(categories)

    # --- Хлебные крошки / предки ---
    def get_ancestors(self, include_self=False):
        """Получает цепочку родителей от текущей до корня"""
        ancestors = []
        current = self.parent
        while current:
            ancestors.append(current)
            current = current.parent
        if include_self:
            ancestors.insert(0, self)
        return list(reversed(ancestors))

    # --- Подкатегории / рекурсивный список ID ---
    def get_descendants_ids(self):
        """Возвращает ID этой категории и всех её подкатегорий"""
        ids = [self.id]
        for child in self.children:
            ids.extend(child.get_descendants_ids())
        return ids

    @classmethod
    def get_by_slug(cls, db_session: Session, slug: str):
        return db_session.query(cls).filter(cls.slug == slug).first()
    
    @classmethod
    def get_category(cls, db_session: Session, category_id):
        return db_session.query(cls).filter(cls.id == category_id).first()
    
    @classmethod
    def get_subcategories(cls, db_session: Session, parent_id: int):
        return db_session.query(cls).filter(cls.parent_id == parent_id).order_by(cls.name.asc(), cls.id.asc()).all()
    
