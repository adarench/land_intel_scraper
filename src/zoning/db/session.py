from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from zoning.config.settings import get_settings


def get_engine(echo: bool = False):
    settings = get_settings()
    connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
    return create_engine(settings.database_url, echo=echo, future=True, connect_args=connect_args)

def get_session() -> Session:
    session_local = sessionmaker(bind=get_engine(), class_=Session, expire_on_commit=False)
    return session_local()
