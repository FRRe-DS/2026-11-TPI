import os
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

# pool_pre_ping: si MySQL cerró una conexión vieja, la detecta y abre otra
engine = create_engine(
    settings.DATABASE_URL,
    pool_pre_ping=True,
    echo=os.getenv("SQL_ECHO", "false").lower() == "true",
    pool_size=20,       # conexiones fijas (antes 5)
    max_overflow=30,    # conexiones extra en picos (antes 10)
    pool_timeout=10,    # si no hay conexión, error a los 10 s en vez de 30
)
SessionLocal = sessionmaker(engine)


class Base(DeclarativeBase):
    pass


def get_db() -> Iterator[Session]:
    """Abre una sesión por pedido HTTP y la cierra al terminar."""
    with SessionLocal() as db:
        yield db