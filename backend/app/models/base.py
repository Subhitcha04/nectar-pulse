from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """ORM mappings only describe the tables (the schema itself is created by alembic migrations).
    PITFALL: no relationship() on purpose. In async SQLAlchemy a lazy-loaded relationship raises
    MissingGreenlet. Query the related rows explicitly with select()/join instead."""
