from sqlalchemy import Table, Column, Integer, ForeignKey, Index
from database import Base

article_tags = Table(
    'article_tags',
    Base.metadata,
    Column('article_id', Integer, ForeignKey('articles.id')),
    Column('tag_id', Integer, ForeignKey('tags.id'))
)

Index('ix_article_tags_article_tag', article_tags.c.article_id, article_tags.c.tag_id)
Index('ix_article_tags_tag_id', article_tags.c.tag_id)
