from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from database import Base
# здесь модели то есть классы то есть то что будем сохранять в бд

class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Track(Base):
    __tablename__ = "tracks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)

    title: Mapped[str] = mapped_column(String(256))
    performer: Mapped[str | None] = mapped_column(String(256), nullable=True)
    duration: Mapped[int | None] = mapped_column(Integer, nullable=True)

    file_id: Mapped[str] = mapped_column(String(256))
    file_unique_id: Mapped[str] = mapped_column(String(128), index=True)

    added_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# НОВОЕ: исполнитель - отдельная сущность. Он "коллекция альбомов":
# альбомы ссылаются на него через Collection.artist_id, а его треки - это треки всех его альбомов.
class Artist(Base):
    __tablename__ = "artists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# альбом или плейлист (одна таблица, различаются полем kind)
class Collection(Base):
    __tablename__ = "collections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))   # "album" | "playlist"
    name: Mapped[str] = mapped_column(String(64))
    # ИЗМЕНЕНО: вместо текстового поля artist - ссылка на исполнителя (None = не задан; только для альбомов)
    artist_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("artists.id"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# связь "трек лежит в коллекции". Трек хранится один раз, а здесь только ссылки.
# position задаёт порядок треков внутри коллекции.
class CollectionTrack(Base):
    __tablename__ = "collection_tracks"

    collection_id: Mapped[int] = mapped_column(Integer, ForeignKey("collections.id"), primary_key=True)
    track_id: Mapped[int] = mapped_column(Integer, ForeignKey("tracks.id"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer)


class Favorite(Base):
    __tablename__ = "favorites"

    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), primary_key=True)
    track_id: Mapped[int] = mapped_column(Integer, ForeignKey("tracks.id"), primary_key=True)
    added_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())