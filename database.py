# =====================================================================
#  database.py — подключение к базе данных
#
#  Здесь только техническая часть: где лежит база, как к ней
#  подключаться и как создать таблицы. Сами таблицы описаны в models.py.
# =====================================================================

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

# адрес базы: SQLite (обычный файл bot.db в папке запуска) + асинхронный драйвер aiosqlite
DATABASE_URL = "sqlite+aiosqlite:///bot.db"

# engine — "двигатель", держит соединения с базой. echo=True покажет все SQL-запросы в консоли
engine = create_async_engine(DATABASE_URL, echo=False)

# фабрика сессий. Сессия = один "разговор" с базой: прочитали, изменили, сохранили (commit).
# expire_on_commit=False — после commit объекты можно читать дальше без повторного запроса
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


# от этого класса наследуются все модели, так SQLAlchemy узнаёт про таблицы
class Base(DeclarativeBase):
    pass


# вызывается при запуске: создаёт недостающие таблицы.
# Уже существующие не трогает и новые колонки в них НЕ добавляет
async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)