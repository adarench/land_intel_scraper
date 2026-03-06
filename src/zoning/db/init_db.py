from zoning.db.base import Base
from zoning.db.session import get_engine
from zoning.models import entities  # noqa: F401


def create_all() -> None:
    Base.metadata.create_all(bind=get_engine())


def upgrade_head() -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")
