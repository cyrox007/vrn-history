from sqlalchemy import Column, DateTime, Integer, String, Text, func

from database import Base


class CitationTemplateVersion(Base):
    __tablename__ = "citation_template_versions"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    pattern = Column(Text)
    author = Column(String(50), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    restored_from = Column(Integer)
