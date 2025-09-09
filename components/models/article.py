from datetime import datetime

from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey, func
from sqlalchemy.orm import relationship, Session

from database import Base

from components.models.associations import article_tags
from components.models.category import Category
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
    
    @staticmethod
    def _get_all_subcategory_ids(category):
        """Получаем ID категории и всех её подкатегорий"""
        ids = [category.id]
        for child in category.children:
            ids.extend(Article._get_all_subcategory_ids(child))
        return ids

    @staticmethod
    def _build_breadcrumbs( db_session, category):
        """Строим цепочку хлебных крошек"""
        breadcrumbs = []
        while category:
            breadcrumbs.append({'id': category.id, 'name': category.name, 'slug': category.slug})
            category = category.parent
        return reversed(breadcrumbs)
    
    @staticmethod
    def build_category_tree(categories, parent_id=None):
        tree = []
        for category in categories:
            if category.parent_id == parent_id:
                children = Article.build_category_tree(categories=categories, parent_id=category.id)
                tree.append({
                    'category': category,
                    'children': children
                })
        return tree
    
    @classmethod
    def get_all(cls, db_session: Session):
        return db_session.query(cls).all()
    
    @classmethod
    def get_articles(cls, db_session: Session, category_id=None, page=1, per_page=10, sort='id', order='asc'):
        offset = (page - 1) * per_page

        # Инициализируем запрос
        articles_query = db_session.query(cls)

        if category_id:
            articles_query = articles_query.filter(cls.category_id == category_id)

        # Простая сортировка
        if sort == 'id':
            articles_query = articles_query.order_by(Article.id if order == 'asc' else Article.id.desc())
        elif sort == 'title':
            articles_query = articles_query.order_by(Article.title if order == 'asc' else Article.title.desc())
        elif sort == 'created_at':
            articles_query = articles_query.order_by(Article.created_at if order == 'asc' else Article.created_at.desc())

        # Выполняем запрос и пагинацию
        articles = articles_query.limit(per_page).offset(offset).all()

        total = articles_query.count()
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

class ArticleView(Base):
    __tablename__ = 'article_views'

    id = Column(Integer, primary_key=True)
    article_id = Column(Integer, ForeignKey('articles.id'), nullable=False, index=True)
    viewed_at = Column(DateTime, default=datetime.utcnow)
    ip_address = Column(String(45))  # IPv4 + IPv6
    user_agent = Column(Text)  # Для парсинга устройства
    referrer = Column(Text)
    session_id = Column(String(255), index=True)  # Для уникальности
    duration_seconds = Column(Integer, default=0)  # Время на странице
    scroll_depth = Column(Integer, default=0)  # 0–100%

    # 🌍 Новые поля: география
    country = Column(String(100), index=True)
    city = Column(String(100), index=True)

    # 📱 Устройства (опционально)
    device_type = Column(String(20))  # desktop, mobile, tablet
    browser = Column(String(50))
    os = Column(String(50))

    article = relationship("Article", backref="views")

    @classmethod
    def top_articles(cls, db_session: Session):
        top_articles = (
            db_session.query(
                Article.id,
                Article.title,
                func.count(ArticleView.id).label('views'),
                func.avg(ArticleView.duration_seconds).label('avg_duration'),
                func.avg(ArticleView.scroll_depth).label('avg_scroll')
            )
            .join(Article.views)
            .group_by(Article.id)
            .order_by(func.count(ArticleView.id).desc())
            .limit(10)
            .all()
        )
        return top_articles
    
    @classmethod
    def device_stats(cls, db_session: Session = None):
        device_stats = (
            db_session.query(
                ArticleView.device_type,
                func.count(ArticleView.id).label('count')
            )
            .filter(ArticleView.device_type.in_(['desktop', 'mobile', 'tablet']))
            .group_by(ArticleView.device_type)
            .all()
        )
        return [
            {'type': d[0], 'count': d[1]} for d in device_stats
        ]
