# ====================================================================
#  models.py — таблицы базы данных
#
#  Один класс = одна таблица, одно поле = одна колонка.
#  Связи между таблицами:
#    User ─┬─ Track ──── TrackArtist ──── Artist
#          └─ Collection ── CollectionTrack ── Track
# ====================================================================

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from database import Base

# Пользователь бота. id = его telegram id
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# Трек в библиотеке. Сам файл хранится на серверах Telegram, у нас только его id:
# file_id — чтобы отправить файл обратно, file_unique_id — чтобы не сохранить дважды.
# performer — тег исполнителя как есть, lyrics — текст песни
class Track(Base):
    __tablename__ = "tracks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)

    title: Mapped[str] = mapped_column(String(256))
    performer: Mapped[str | None] = mapped_column(String(256), nullable=True)
    duration: Mapped[int | None] = mapped_column(Integer, nullable=True)

    file_id: Mapped[str] = mapped_column(String(256))
    lyrics: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_unique_id: Mapped[str] = mapped_column(String(128), index=True)

    added_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# Исполнитель. Создаётся автоматически из тегов, у каждого пользователя свои
class Artist(Base):
    __tablename__ = "artists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# Связка "трек ↔ исполнитель". У трека может быть много исполнителей и наоборот
class TrackArtist(Base):
    __tablename__ = "track_artists"

    track_id: Mapped[int] = mapped_column(Integer, ForeignKey("tracks.id"), primary_key=True)
    artist_id: Mapped[int] = mapped_column(Integer, ForeignKey("artists.id"), primary_key=True, index=True)


# Альбом или плейлист: одна таблица, различаются полем kind
class Collection(Base):
    __tablename__ = "collections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))   # "album" | "playlist"
    name: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# Связка "трек лежит в коллекции". Трек хранится один раз, здесь только ссылки.
# position — порядковый номер внутри коллекции
class CollectionTrack(Base):
    __tablename__ = "collection_tracks"

    collection_id: Mapped[int] = mapped_column(Integer, ForeignKey("collections.id"), primary_key=True)
    track_id: Mapped[int] = mapped_column(Integer, ForeignKey("tracks.id"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer)


# Избранное. Таблица готова, но кнопок в боте пока нет
class Favorite(Base):
    __tablename__ = "favorites"

    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), primary_key=True)
    track_id: Mapped[int] = mapped_column(Integer, ForeignKey("tracks.id"), primary_key=True)
    added_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())