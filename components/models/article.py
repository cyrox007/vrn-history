from components.models.source import ArticleCitation
from datetime import datetime, timedelta
from typing import List, Dict, Any

from sqlalchemy import Column, Date, Integer, String, Text, DateTime, ForeignKey, Index, extract, func, or_
from sqlalchemy.orm import relationship, Session, joinedload, selectinload, load_only

from database import Base

from components.models.associations import article_tags
from components.models.category import Category
from components.models.tags import Tag
from components.models.research import ArticleProfile, ArticleRelation, ArticleSource

class Article(Base):
    __tablename__ = 'articles'
    __table_args__ = (
        Index('ix_articles_status_created_id', 'status', 'created_at', 'id'),
        Index('ix_articles_status_title_id', 'status', 'title', 'id'),
        Index('ix_articles_category_status_id', 'category_id', 'status', 'id'),
        Index('ix_articles_category_status_updated', 'category_id', 'status', 'updated_at', 'created_at', 'id'),
        Index('ix_articles_category_title_id', 'category_id', 'title', 'id'),
        Index('ix_articles_author_id', 'author_id'),
    )

    id = Column(Integer, primary_key=True)
    title = Column(String(255), nullable=False)
    content = Column(Text, nullable=False)
    slug = Column(String(255), unique=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    status = Column(String(50), default="published")
    preview_image = Column(String(255), nullable=True)
    commemoration_date = Column(Date, nullable=True)  # например: 1925-10-22
    commemoration_type = Column(String(50), nullable=True)  # 'clergy_death', 'temple_feast', и т.д.

    author_id = Column(Integer, ForeignKey('users.id'))
    author = relationship("User", back_populates="articles")

    category_id = Column(Integer, ForeignKey('categories.id'))

    category = relationship("Category", back_populates="articles")
    tags = relationship("Tag", secondary=article_tags, back_populates="articles")
    profile = relationship(
        "ArticleProfile", back_populates="article", uselist=False,
        cascade="all, delete-orphan",
    )
    sources = relationship(
        "ArticleSource", back_populates="article",
        cascade="all, delete-orphan",
        order_by="ArticleSource.position, ArticleSource.id",
    )
    outgoing_relations = relationship(
        "ArticleRelation", foreign_keys="ArticleRelation.article_id",
        back_populates="article", cascade="all, delete-orphan",
    )
    incoming_relations = relationship(
        "ArticleRelation", foreign_keys="ArticleRelation.related_article_id",
        back_populates="related_article", cascade="all, delete-orphan",
    )

    def __repr__(self):
        return f"<Article {self.id}>"

    @staticmethod
    def _build_breadcrumbs(category):
        """Строим цепочку хлебных крошек"""
        breadcrumbs = []
        while category:
            breadcrumbs.append({'id': category.id, 'name': category.name, 'slug': category.slug})
            category = category.parent
        return reversed(breadcrumbs)
    
    @classmethod
    def get_all(cls, db_session: Session):
        """ получаем весь список """
        return db_session.query(cls).all()
    
    @classmethod
    def get_by_id(cls, db_session: Session, article_id: int):
        """ Получаем статью по ее ID """
        return db_session.get(cls, article_id)
    
    @classmethod
    def get_articles(
        cls, 
        db_session: Session, category_id: int = None, page: int = 1, per_page: int = 10, 
        sort: str = 'id' , order: str = 'asc', status_filter: str|list = None
    ):
        """ Метод для получения списка статей с пагинецией и фильтрацией """
        page = max(1, int(page))
        per_page = min(100, max(1, int(per_page)))
        query = db_session.query(cls)
        if category_id is not None:
            query = query.filter(cls.category_id == category_id)
        if status_filter is not None:
            query = query.filter(
                cls.status.in_(status_filter) if isinstance(status_filter, (list, tuple))
                else cls.status == status_filter
            )
        column = {
            'id': cls.id, 'title': cls.title,
            'created_at': cls.created_at, 'status': cls.status,
        }.get(sort, cls.id)
        ordering = column.desc() if order == 'desc' else column.asc()
        order_columns = [ordering]
        if column is not cls.id:
            order_columns.append(cls.id.desc() if order == 'desc' else cls.id.asc())
        total = query.order_by(None).count()
        articles = (
            query.options(joinedload(cls.category), selectinload(cls.tags))
            .order_by(*order_columns)
            .offset((page - 1) * per_page).limit(per_page).all()
        )
        return articles, (total + per_page - 1) // per_page
    
    @classmethod
    def check_slug(cls, db_session: Session, slug):
        """ Проверяем не занят ли слаг """
        return db_session.query(cls).filter_by(slug=slug).first()
    
    @classmethod
    def get_today_commemorations(cls, db_session: Session, today=None):
        """Возвращает статьи, у которых день и месяц commemoration_date совпадают с сегодняшними"""
        from datetime import datetime
        today = today or datetime.utcnow().date()
        month, day = today.month, today.day

        return (
            db_session.query(cls)
            .filter(
                cls.status == 'published',
                cls.commemoration_date.isnot(None),
                extract('month', cls.commemoration_date) == month,
                extract('day', cls.commemoration_date) == day
            )
            .options(joinedload(cls.category), selectinload(cls.tags))
            .order_by(cls.title, cls.id)
            .all()
        )
    
    @classmethod
    def create_with_tags_and_preview(
        cls, 
        db_session: Session, 
        title, 
        content, 
        slug, 
        category_id, 
        author_id, 
        tags_str=None, 
        preview_url=None, 
        status='published',
        # === НОВЫЕ ПАРАМЕТРЫ ===
        commemoration_date=None,
        commemoration_type=None,
        commit=True,
    ):
        """ Метод создания статьи """
        selected_tags = Tag.resolve_many(db_session, tags_str)

        # 3. Создание статьи
        article = cls(
            title=title,
            content=content,
            slug=slug,
            category_id=category_id,
            author_id=author_id,
            preview_image=preview_url,
            status=status,
            # === НОВЫЕ ПОЛЯ ===
            commemoration_date=commemoration_date,
            commemoration_type=commemoration_type
        )
        article.tags.extend(selected_tags)

        db_session.add(article)
        if commit:
            db_session.commit()
        else:
            db_session.flush()

        return article
    
    @classmethod
    def get_published_by_slug(cls, db_session: Session, article_slug: str):
        """Return a published article by its globally unique slug.

        The category is deliberately not checked here. A request can contain an
        outdated category slug after an article has been moved; the view must
        still find the article and permanently redirect that URL to its current
        canonical address.
        """
        return (
            db_session.query(cls)
            .options(
                joinedload(cls.category),
                joinedload(cls.author),
                selectinload(cls.tags),
                joinedload(cls.profile),
                selectinload(cls.sources),
                selectinload(cls.citations).joinedload(ArticleCitation.source),
                selectinload(cls.outgoing_relations)
                    .joinedload(ArticleRelation.related_article)
                    .joinedload(cls.category),
            )
            .filter(
                cls.slug == article_slug,
                cls.status == 'published'
            )
            .first()
        )
    
    @classmethod
    def delete_article(cls, db_session: Session, article):
        """ Полное удаление статьи из БД """
        try:
            db_session.delete(article)
            db_session.commit()
        except Exception as e:
            db_session.rollback()

    @classmethod
    def articles_count(cls, session: Session, status=None) -> int:
        query = session.query(cls.id)
        if status is not None:
            query = query.filter(cls.status == status)
        return query.count()
    
    @classmethod
    def content_quality_stats(cls, session: Session, actor_id=None) -> dict:
        from services.historical_access import article_manageable
        from components.models.user import User
        from sqlalchemy import true
        scope = true() if actor_id is None else article_manageable(session.get(User, actor_id))
        stats = session.query(
            func.count().filter(cls.status == "published").label("published"),
            func.count().filter(cls.status == "draft").label("draft"),
            func.count().filter(cls.status == "deleted").label("deleted"),

            func.count().filter(
                cls.status == "published",
                or_(
                    cls.content == None,
                    cls.content == "",
                    cls.content == "<p><br></p>",
                    cls.content == "<p></p>",
                )
            ).label("empty"),

            func.count().filter(
                cls.status == "published",
                or_(
                    cls.preview_image == None,
                    cls.preview_image == ""
                )
            ).label("no_preview"),

            func.count().filter(
                cls.category_id == None
            ).label("no_category"),
        ).filter(scope).one()

        result = stats._asdict()
        from services.research_review import question_stats
        result.update(question_stats(session,actor_id))
        return result
    
    @classmethod
    def get_problematic_articles(cls, session: Session, actor_id=None, *,
                                 research_offset=0, research_limit=50,
                                 research_type=None, research_status=None,
                                 quality_offsets=None, quality_limit=25) -> dict:
        """Группы проблем, с ограниченной страницей для панели при её запросе."""
        if quality_offsets is not None and (not 1 <= quality_limit <= 100 or
                any(offset < 0 for offset in quality_offsets.values())):
            raise ValueError("Недопустимая пагинация")
        from services.historical_access import article_manageable
        from components.models.user import User
        from sqlalchemy import true
        scope = true() if actor_id is None else article_manageable(session.get(User, actor_id))
        def rows(query,key):
            query=query.filter(scope).order_by(cls.created_at.asc(),cls.id.asc())
            # Прежние служебные потребители получают полную выборку; панель
            # загружает только нужные строки и поля каждого модала.
            if quality_offsets is not None:
                query=query.options(load_only(cls.id,cls.title,cls.created_at)).offset(
                    quality_offsets.get(key,0)).limit(quality_limit)
            return query.all()
        return {
            "empty_content":rows(session.query(cls).filter(
                cls.status=="published",or_(cls.content==None,cls.content=="",cls.content=="<p><br></p>",cls.content=="<p></p>")),"empty_content"),
            "no_preview":rows(session.query(cls).filter(
                cls.status=="published",or_(cls.preview_image==None,cls.preview_image=="")),"no_preview"),
            "no_category":rows(session.query(cls).filter(cls.category_id==None),"no_category"),
            "draft":rows(session.query(cls).filter(cls.status=="draft"),"draft"),
            "research":cls._research_problematic(session,actor_id,research_offset,
                research_limit,research_type,research_status),
        }

    @classmethod
    def _research_problematic(cls,session,actor_id,offset,limit,suggestion_type,status):
        from services.research_review import question_article_ids
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Недопустимая пагинация")
        ids = question_article_ids(session,actor_id,suggestion_type,status)
        return session.query(cls).filter(cls.id.in_(ids)).options(
            load_only(cls.id,cls.title,cls.created_at,cls.status,cls.author_id)
        ).order_by(cls.created_at.asc(),cls.id.asc()).offset(offset).limit(limit).all()


class ArticleView(Base):
    __tablename__ = 'article_views'
    __table_args__ = (Index('ix_article_views_viewed_at', 'viewed_at'),)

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

    # -----------------------------
    # 1. Топ статей
    # -----------------------------
    @classmethod
    def top_articles(cls, db_session: Session, actor=None) -> List[Dict[str, Any]]:
        from services.historical_access import article_manageable
        from sqlalchemy import true
        scope = true() if actor is None else article_manageable(actor)
        result = (
            db_session.query(
                Article.id,
                Article.title,
                func.count(ArticleView.id).label('views'),
                func.avg(ArticleView.duration_seconds).label('avg_duration'),
                func.avg(ArticleView.scroll_depth).label('avg_scroll')
            )
            .join(Article.views)
            .filter(scope)
            .group_by(Article.id)
            .order_by(func.count(ArticleView.id).desc())
            .limit(10)
            .all()
        )

        return [
            {
                'id': r.id,
                'title': r.title,
                'views': r.views,
                'avg_duration': round(float(r.avg_duration or 0), 1),
                'avg_scroll': int(round(r.avg_scroll or 0))
            }
            for r in result
        ]
    
    # -----------------------------
    # 2. Устройства (с процентами и цветами)
    # -----------------------------
    @classmethod
    def device_stats(cls, db_session: Session) -> Dict[str, Any]:
        raw_stats = (
            db_session.query(
                ArticleView.device_type,
                func.count(ArticleView.id).label('count')
            )
            .filter(ArticleView.device_type.in_(['desktop', 'mobile', 'tablet']))
            .group_by(ArticleView.device_type)
            .all()
        )
        device_order = {'desktop': 0, 'mobile': 1, 'tablet': 2}
        raw_stats = sorted(
            raw_stats,
            key=lambda row: device_order.get(row.device_type, 99)
        )

        total = sum(row.count for row in raw_stats)
        colors = {'desktop': '#4a90e2', 'mobile': '#7ed321', 'tablet': '#bd10e0'}

        data = []
        offset = 0
        for row in raw_stats:
            percent = (row.count / total * 100) if total > 0 else 0
            item = {
                'type': row.device_type,
                'count': row.count,
                'percent': round(percent, 1),
                'color': colors.get(row.device_type, '#ccc'),
                'offset': round(offset, 1)
            }
            data.append(item)
            offset += percent

        return {
            'data': data,
            'total': total
        }
    
    # -----------------------------
    # 3. Просмотры по дням (последние 7 дней)
    # -----------------------------
    @classmethod
    def daily_views(cls, db_session: Session, days: int = 7) -> Dict[str, Any]:
        since = datetime.utcnow().replace(
            hour=0, minute=0, second=0, microsecond=0
        ) - timedelta(days=days - 1)
        result = (
            db_session.query(
                func.date(ArticleView.viewed_at).label('date'),
                func.count(ArticleView.id).label('views')
            )
            .filter(ArticleView.viewed_at >= since)
            .group_by('date')
            .order_by('date')
            .all()
        )

        # Генерируем все дни
        start_date = since.date()
        labels = [(start_date + timedelta(days=i)) for i in range(days)]
        date_map = {str(r.date): r.views for r in result}
        views = [date_map.get(day.isoformat(), 0) for day in labels]
        max_views = max(views) if views else 0

        # 📏 Рассчитываем "красивые" метки по оси Y
        def calculate_y_ticks(max_val):
            if max_val <= 0:
                return [0]
            # Определяем порядок величины: 1, 10, 100...
            order = 10 ** (len(str(max_val)) - 1)
            # Берём шаг: 1, 2, 5, 10, 20, 50, 100...
            candidates = [1, 2, 5, 10, 20, 25, 50, 100, 200, 500]
            step = 1
            for c in candidates:
                if c > max_val / 5:  # хотим ~5–6 делений
                    break
                step = c
            # Убедимся, что step не слишком мал
            step = max(step, 1)
            return list(range(0, max_val + step, step))

        y_ticks = calculate_y_ticks(max_views)

        return {
            'labels': [d.strftime('%d.%m') for d in labels],
            'dates': labels,
            'views': views,
            'max_views': max_views,
            'y_ticks': y_ticks
        }
    
    # -----------------------------
    # 4. Активность по часам (тепловая карта)
    # -----------------------------
    @classmethod
    def hourly_activity(cls, db_session: Session, days: int = 7) -> List[int]:
        since = datetime.utcnow().replace(
            hour=0, minute=0, second=0, microsecond=0
        ) - timedelta(days=days - 1)
        result = (
            db_session.query(
                extract('hour', ArticleView.viewed_at).label('hour'),
                func.count(ArticleView.id)
            )
            .filter(ArticleView.viewed_at >= since)
            .group_by('hour')
            .order_by('hour')
            .all()
        )

        hourly_map = {int(h): count for h, count in result}
        return [hourly_map.get(h, 0) for h in range(24)]
    
    # -----------------------------
    # 5. Средняя прокрутка и время — как прогресс-бары
    # -----------------------------
    @classmethod
    def engagement_stats(cls, db_session: Session, limit: int = 10, actor=None) -> List[Dict[str, Any]]:
        from services.historical_access import article_manageable
        from sqlalchemy import true
        scope = true() if actor is None else article_manageable(actor)
        result = (
            db_session.query(
                Article.id,
                Article.title,
                func.count(ArticleView.id).label('views'),
                func.avg(ArticleView.duration_seconds).label('avg_duration'),
                func.avg(ArticleView.scroll_depth).label('avg_scroll')
            )
            .join(Article.views)
            .filter(scope)
            .group_by(Article.id)
            .order_by(func.count(ArticleView.id).desc())
            .limit(limit)
            .all()
        )

        return [
            {
                'id': r.id,
                'title': r.title,
                'views': r.views,
                'avg_duration': int(r.avg_duration or 0),
                'avg_scroll': int(round(r.avg_scroll or 0))
            }
            for r in result
        ]
    
