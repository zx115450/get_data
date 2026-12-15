from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from .config import DatabaseSettings
from .context_cache import open_cache


def connect(settings: DatabaseSettings):
    engine = create_engine(settings.database_url.get_secret_value(), pool_pre_ping=True, hide_parameters=True)
    cache = open_cache(settings)
    if cache is not None:
        event.listen(engine, "engine_disposed", lambda _: cache.client.close())
    return engine, sessionmaker(bind=engine, expire_on_commit=False, info={"context_cache": cache})
