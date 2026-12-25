"""Editorial dictionary metadata; original article HTML and scientific citations stay independent."""
from datetime import datetime
from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, false
from database import Base

KINDS = {
    'term': 'Термин', 'position': 'Историческая должность', 'institution': 'Учреждение',
    'unit': 'Административная единица', 'document': 'Вид документа',
}


class DictionaryEntry(Base):
    __tablename__ = 'dictionary_entries'
    __table_args__ = (
        CheckConstraint("kind IN ('term','position','institution','unit','document')", name='ck_dictionary_entry_kind'),
        CheckConstraint('version > 0', name='ck_dictionary_entry_version'),
        UniqueConstraint('fingerprint', name='uq_dictionary_entry_fingerprint'),
        Index('ix_dictionary_entry_term', 'term', 'id'),
    )
    id = Column(Integer, primary_key=True)
    term = Column(String(160), nullable=False)
    kind = Column(String(24), nullable=False)
    definition = Column(String(600), nullable=False)
    citation_id = Column(Integer, ForeignKey('article_citations.id', ondelete='SET NULL'))
    source_article_id = Column(Integer, nullable=False)
    source_id = Column(Integer, nullable=False)
    citation_key = Column(String(36), nullable=False)
    source_fingerprint = Column(String(64), nullable=False)
    source_pages = Column(String(80))
    # Null token means no exact historical confirmation of quote/note exists.
    citation_token = Column(String(64))
    source_quote = Column(Text)
    source_note = Column(Text)
    source_title = Column(String(255))
    fingerprint = Column(String(64), nullable=False)
    active = Column(Boolean, nullable=False, default=False, server_default=false())
    version = Column(Integer, nullable=False, default=1, server_default='1')
    reviewed_by = Column(Integer, ForeignKey('users.id', ondelete='SET NULL'))
    reviewed_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class DictionaryLink(Base):
    __tablename__ = 'dictionary_links'
    __table_args__ = (
        CheckConstraint('version > 0 AND entry_version > 0', name='ck_dictionary_link_version'),
        UniqueConstraint('article_id', 'surface', 'locator_key', name='uq_dictionary_link_occurrence'),
        Index('ix_dictionary_links_article', 'article_id', 'id'),
    )
    id = Column(Integer, primary_key=True)
    article_id = Column(Integer, ForeignKey('articles.id', ondelete='CASCADE'), nullable=False)
    entry_id = Column(Integer, ForeignKey('dictionary_entries.id', ondelete='RESTRICT'), nullable=False)
    entry_version = Column(Integer, nullable=False)
    surface = Column(String(160), nullable=False)
    locator_key = Column(String(64), nullable=False)
    active = Column(Boolean, nullable=False, default=False, server_default=false())
    version = Column(Integer, nullable=False, default=1, server_default='1')
    reviewed_by = Column(Integer, ForeignKey('users.id', ondelete='SET NULL'))
    reviewed_at = Column(DateTime, nullable=False, default=datetime.utcnow)
