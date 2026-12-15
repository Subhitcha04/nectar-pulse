from datetime import datetime

from sqlalchemy import Boolean, Column, ForeignKey, String, Table, func
from sqlalchemy.dialects.mysql import DATETIME, INTEGER
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    full_name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(20), default="technician")  # admin | manager | technician
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=3), server_default=func.now(3))


# plain association table: which buildings a manager/technician may see
user_buildings = Table(
    "user_buildings",
    Base.metadata,
    Column("user_id", INTEGER(unsigned=True), ForeignKey("users.id"), primary_key=True),
    Column("building_id", INTEGER(unsigned=True), ForeignKey("buildings.id"), primary_key=True),
)
