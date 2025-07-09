from datetime import datetime

from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey, func
from sqlalchemy.orm import relationship, Session

from database import Base

from components.models.associations import article_tags
#from components.models.category import Category
from components.models.tags import Tag

from utils.slug import generate_slug


class Article(Base):
    __tablename__ = 'articles'

    id = Column(Integer, primary_key=True)
    title = Column(String(255), nullable=False)
    content = Column(Text, nullable=False)
    slug = Column(String(255), unique=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    preview_image = Column(String(255), nullable=True)

    author_id = Column(Integer, ForeignKey('users.id'))
    author = relationship("User", back_populates="articles")

    category_id = Column(Integer, ForeignKey('categories.id'))

    category = relationship("Category", back_populates="articles")
    tags = relationship("Tag", secondary=article_tags, back_populates="articles")

    def __repr__(self):
        return f"<Article {self.id}>"
    
    @classmethod
    def get_articles(cls, db_session: Session, page=1, per_page=10, sort='id', order='asc'):
        offset = (page - 1) * per_page
        articles = db_session.query(cls)

        # Простая сортировка
        if sort == 'id':
            articles = articles.order_by(Article.id if order == 'asc' else Article.id.desc())
        elif sort == 'title':
            articles = articles.order_by(Article.title if order == 'asc' else Article.title.desc())
        elif sort == 'created_at':
            articles = articles.order_by(Article.created_at if order == 'asc' else Article.created_at.desc())

        articles = articles.limit(per_page).offset(offset).all()

        total = db_session.query(Article).count()
        pages = (total // per_page) + (1 if total % per_page > 0 else 0)

        return articles, pages
    
    @classmethod
    def check_slug(cls, db_session: Session, slug):
        return db_session.query(cls).filter_by(slug=slug).first()
    
    @classmethod
    def create_with_tags_and_preview(cls, db_session: Session, title, content, slug, category_id, author_id, tags_str=None, preview_url=None):
        # 1. Обработка тегов
        selected_tags = []
        if tags_str:
            tag_names = [t.strip() for t in tags_str.split(',') if t.strip()]

            for name in tag_names:
                # Поиск существующего тега по имени (регистронезависимо)
                tag = db_session.query(Tag).filter(func.lower(Tag.name) == func.lower(name)).first()

                if not tag:
                    # Генерируем слаг
                    slug = generate_slug(name)

                    # Проверяем уникальность слага
                    counter = 1
                    original_slug = slug
                    while db_session.query(Tag).filter(Tag.slug == slug).first():
                        slug = f"{original_slug}-{counter}"
                        counter += 1

                    # Создаем новый тег
                    tag = Tag(name=name, slug=slug)
                    db_session.add(tag)
                    db_session.flush()

                selected_tags.append(tag)
        print(slug)
        # 3. Создание статьи
        article = cls(
            title=title,
            content=content,
            slug=slug,
            category_id=category_id,
            author_id=author_id,
            preview_image=preview_url
        )
        article.tags.extend(selected_tags)

        db_session.add(article)
        db_session.commit()

        return article
