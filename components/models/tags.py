from sqlalchemy import Column, ForeignKey, Integer, String, Table, Index, func, or_
from sqlalchemy.orm import Session, relationship

from database import Base
from components.models.associations import article_tags
from utils.slug import generate_slug

class Tag(Base):
    __tablename__ = 'tags'

    id = Column(Integer, primary_key=True)
    name = Column(String(50), unique=True, nullable=False)
    slug = Column(String(60), unique=True, nullable=False)

    articles = relationship("Article", secondary=article_tags, back_populates="tags")


    __table_args__ = (Index('ix_tags_name_lower', func.lower(name)),)

    @classmethod
    def resolve_many(cls, db_session: Session, tags_str):
        """Resolve deduplicated tags in batches without changing an article slug."""
        names = {}
        for value in (tags_str or '').split(','):
            name = value.strip()
            if name:
                if len(name) > 50:
                    raise ValueError('Название тега не должно превышать 50 символов')
                names.setdefault(name.lower(), name)
        if not names:
            return []

        # PostgreSQL handles Unicode case folding in lower() correctly. SQLite's
        # built-in lower() is ASCII-only, so include exact display-name matches as
        # a portable fast path for tests and lightweight local deployments.
        existing = db_session.query(cls).filter(
            or_(
                func.lower(cls.name).in_(tuple(names)),
                cls.name.in_(tuple(names.values())),
            )
        ).all()
        by_name = {tag.name.lower(): tag for tag in existing}
        missing = {key: name for key, name in names.items() if key not in by_name}
        if missing:
            bases = {
                key: generate_slug(name)[:60].strip('-') or 'tag'
                for key, name in missing.items()
            }
            conditions = [
                or_(cls.slug == base, cls.slug.like(base + '-%'))
                for base in set(bases.values())
            ]
            used_slugs = {
                slug for (slug,) in db_session.query(cls.slug).filter(or_(*conditions)).all()
            }
            for key, name in missing.items():
                base = bases[key]
                tag_slug = base
                counter = 1
                while tag_slug in used_slugs:
                    suffix = f'-{counter}'
                    tag_slug = base[:60 - len(suffix)] + suffix
                    counter += 1
                used_slugs.add(tag_slug)
                tag = cls(name=name, slug=tag_slug)
                db_session.add(tag)
                by_name[key] = tag
            db_session.flush()
        return [by_name[key] for key in names]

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
