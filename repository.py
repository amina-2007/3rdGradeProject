# ====================================================================
#  repository.py — все запросы к базе
#
#  main.py не работает с базой напрямую, а вызывает функции отсюда.
#  Первым аргументом всегда идёт session (открытое соединение с базой).
#  Проверка user_id в запросах нужна, чтобы нельзя было получить чужое.
#
#  Шпаргалка по SQLAlchemy:
#    select / delete — прочитать / удалить
#    session.add     — добавить объект
#    session.commit  — сохранить изменения
# ====================================================================

import asyncio
import re

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models import Artist, Collection, CollectionTrack, Favorite, Track, TrackArtist, User

# замок: не даёт двум пользователям или задачам одновременно менять исполнителей
_artist_lock = asyncio.Lock()

# чем разделяются исполнители в теге. "&" специально не режем (Simon & Garfunkel)
_SPLIT_RE = re.compile(r"\s*(?:[,;]|[(\[]?\b(?:feat|ft)\b\.?|\bfeaturing\b)\s*", re.IGNORECASE)
# "(feat. X)" в названии трека
_TITLE_FEAT_RE = re.compile(r"[(\[]\s*(?:feat\.?|ft\.?|featuring)\s+([^)\]]+)[)\]]", re.IGNORECASE)


# ====================================================================
#  ПОЛЬЗОВАТЕЛИ
# ====================================================================

# Создаёт пользователя или обновляет его username (update + insert = upsert)
async def upsert_user(session: AsyncSession, user_id: int, username: str | None) -> None:
    user = await session.get(User, user_id)
    if user is None:
        session.add(User(id=user_id, username=username))
    else:
        user.username = username
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()



# ====================================================================
#  ТРЕКИ
# ====================================================================

# Сохраняет трек и привязывает исполнителей. Если такой файл уже есть, вернёт его
async def add_track(
    session: AsyncSession,
    user_id: int,
    title: str,
    performer: str | None,
    duration: int | None,
    file_id: str,
    file_unique_id: str,
) -> Track:
    result = await session.execute(
        select(Track).where(Track.user_id == user_id, Track.file_unique_id == file_unique_id)
    )
    track = result.scalars().first()
    if track is None:
        track = Track(
            user_id=user_id,
            title=title,
            performer=performer,
            duration=duration,
            file_id=file_id,
            file_unique_id=file_unique_id,
        )
        session.add(track)
        await session.commit()
        await session.refresh(track)

    await link_artists(session, track)
    return track

# Все треки пользователя в порядке добавления
async def list_tracks(session: AsyncSession, user_id: int) -> list[Track]:
    result = await session.execute(
        select(Track).where(Track.user_id == user_id).order_by(Track.id)
    )
    return list(result.scalars().all())

# Один трек по id (None, если не найден или чужой)
async def get_track(session: AsyncSession, track_id: int, user_id: int) -> Track | None:
    result = await session.execute(
        select(Track).where(Track.id == track_id, Track.user_id == user_id)
    )
    return result.scalar_one_or_none()

# Записывает текст песни. lyrics=None удаляет его
async def set_lyrics(session: AsyncSession, track_id: int, user_id: int, lyrics: str | None) -> None:
    track = await get_track(session, track_id, user_id)
    if track is not None:
        track.lyrics = lyrics
        await session.commit()

# Удаляет трек: сначала все ссылки на него, потом сам трек
async def delete_track(session: AsyncSession, track_id: int, user_id: int) -> bool:
    track = await get_track(session, track_id, user_id)
    if track is None:
        return False
    await session.execute(delete(CollectionTrack).where(CollectionTrack.track_id == track_id))
    await session.execute(delete(TrackArtist).where(TrackArtist.track_id == track_id))
    await session.execute(delete(Favorite).where(Favorite.track_id == track_id))
    await session.execute(delete(Track).where(Track.id == track_id))
    await session.commit()
    return True


# ====================================================================
#  АЛЬБОМЫ И ПЛЕЙЛИСТЫ
# ====================================================================

# Создаёт пустой альбом или плейлист
async def create_collection(session: AsyncSession, user_id: int, kind: str, name: str) -> Collection:
    col = Collection(user_id=user_id, kind=kind, name=name)
    session.add(col)
    await session.commit()
    await session.refresh(col)
    return col

# Одна коллекция по id (None, если не найдена или чужая)
async def get_collection(session: AsyncSession, col_id: int, user_id: int) -> Collection | None:
    result = await session.execute(
        select(Collection).where(Collection.id == col_id, Collection.user_id == user_id)
    )
    return result.scalar_one_or_none()

# Коллекции нужного типа вместе с числом треков: [(коллекция, 5), ...]
async def list_collections(session: AsyncSession, user_id: int, kind: str) -> list[tuple[Collection, int]]:
    result = await session.execute(
        select(Collection, func.count(CollectionTrack.track_id))
        .outerjoin(CollectionTrack, CollectionTrack.collection_id == Collection.id)
        .where(Collection.user_id == user_id, Collection.kind == kind)
        .group_by(Collection.id)
        .order_by(Collection.id)
    )
    return [(c, n) for c, n in result.all()]

# Треки коллекции по порядку
async def collection_tracks(session: AsyncSession, col_id: int) -> list[Track]:
    result = await session.execute(
        select(Track)
        .join(CollectionTrack, CollectionTrack.track_id == Track.id)
        .where(CollectionTrack.collection_id == col_id)
        .order_by(CollectionTrack.position, Track.id)
    )
    return list(result.scalars().all())

# Сколько треков в коллекции
async def collection_size(session: AsyncSession, col_id: int) -> int:
    result = await session.execute(
        select(func.count()).select_from(CollectionTrack).where(CollectionTrack.collection_id == col_id)
    )
    return result.scalar_one()

# Кладёт трек в конец коллекции (повторно не добавляет)
async def add_to_collection(session: AsyncSession, col: Collection, track: Track) -> None:
    # позиция = самая большая в коллекции + 1
    if await session.get(CollectionTrack, (col.id, track.id)) is None:
        last = await session.execute(
            select(func.max(CollectionTrack.position)).where(CollectionTrack.collection_id == col.id)
        )
        session.add(CollectionTrack(collection_id=col.id, track_id=track.id, position=(last.scalar() or 0) + 1))
        await session.commit()

# Убирает трек из коллекции, из библиотеки он не пропадает
async def remove_from_collection(session: AsyncSession, col_id: int, track_id: int, user_id: int) -> None:
    if await get_collection(session, col_id, user_id) is None:
        return
    await session.execute(
        delete(CollectionTrack).where(
            CollectionTrack.collection_id == col_id, CollectionTrack.track_id == track_id
        )
    )
    await session.commit()

# Переименовывает коллекцию
async def update_collection(session: AsyncSession, col_id: int, user_id: int, name: str) -> None:
    col = await get_collection(session, col_id, user_id)
    if col is not None:
        col.name = name
        await session.commit()

# Удаляет коллекцию, треки остаются
async def delete_collection(session: AsyncSession, col_id: int, user_id: int) -> None:
    if await get_collection(session, col_id, user_id) is None:
        return
    await session.execute(delete(CollectionTrack).where(CollectionTrack.collection_id == col_id))
    await session.execute(delete(Collection).where(Collection.id == col_id))
    await session.commit()


# ====================================================================
#  ИСПОЛНИТЕЛИ (всё автоматически)
# ====================================================================

# Разбирает тег на имена: "A, B feat. C" -> ["A", "B", "C"]
# плюс смотрит на "(feat. X)" в названии трека
def split_artists(performer: str | None, title: str) -> list[str]:
    parts = _SPLIT_RE.split(performer or "")
    for feat in _TITLE_FEAT_RE.findall(title):
        parts += _SPLIT_RE.split(feat)

    names: dict[str, str] = {}  # ключ без учёта регистра -> имя, чтобы не было дублей
    for part in parts:
        name = part.strip(" ()[]")[:64].strip()
        if name:
            names.setdefault(name.casefold(), name)
    return list(names.values())

# Для каждого имени из трека находит или создаёт исполнителя и связывает с треком
async def link_artists(session: AsyncSession, track: Track) -> None:
    async with _artist_lock:
        # known — уже существующие исполнители, поиск без учёта регистра
        result = await session.execute(select(Artist).where(Artist.user_id == track.user_id))
        known = {a.name.casefold(): a for a in result.scalars().all()}
        for name in split_artists(track.performer, track.title):
            artist = known.get(name.casefold())
            if artist is None:
                artist = Artist(user_id=track.user_id, name=name)
                session.add(artist)
                await session.flush()  # чтобы появился id
            if await session.get(TrackArtist, (track.id, artist.id)) is None:
                session.add(TrackArtist(track_id=track.id, artist_id=artist.id))
        await session.commit()

# Запускается при старте бота
async def sync_artists(session: AsyncSession) -> None:
    """Пересобирает связи по всем трекам: подхватывает старую базу и изменения правил разделения."""
    # стираем все связи и строим заново по тегам
    await session.execute(delete(TrackArtist))
    await session.commit()
    result = await session.execute(select(Track).order_by(Track.id))
    for track in result.scalars().all():
        await link_artists(session, track)

# Один исполнитель по id
async def get_artist(session: AsyncSession, artist_id: int, user_id: int) -> Artist | None:
    result = await session.execute(
        select(Artist).where(Artist.id == artist_id, Artist.user_id == user_id)
    )
    return result.scalar_one_or_none()

# Исполнители по алфавиту с числом треков: [(исполнитель, 3), ...]
async def list_artists(session: AsyncSession, user_id: int) -> list[tuple[Artist, int]]:
    result = await session.execute(
        select(Artist, func.count(TrackArtist.track_id))
        .join(TrackArtist, TrackArtist.artist_id == Artist.id)  # без треков = не показываем
        .where(Artist.user_id == user_id)
        .group_by(Artist.id)
    )
    return sorted(((a, n) for a, n in result.all()), key=lambda row: row[0].name.casefold())

# Все треки с участием исполнителя
async def artist_tracks(session: AsyncSession, artist_id: int) -> list[Track]:
    result = await session.execute(
        select(Track)
        .join(TrackArtist, TrackArtist.track_id == Track.id)
        .where(TrackArtist.artist_id == artist_id)
        .order_by(Track.id)
    )
    return list(result.scalars().all())

# Альбомы, где есть хотя бы один его трек (плейлисты не считаются)
async def artist_albums(session: AsyncSession, artist_id: int) -> list[Collection]:
    result = await session.execute(
        select(Collection)
        .join(CollectionTrack, CollectionTrack.collection_id == Collection.id)
        .join(TrackArtist, TrackArtist.track_id == CollectionTrack.track_id)
        .where(TrackArtist.artist_id == artist_id, Collection.kind == "album")
        .distinct()
        .order_by(Collection.id)
    )
    return list(result.scalars().all())

# Все исполнители, встречающиеся в коллекции
async def collection_artists(session: AsyncSession, col_id: int) -> list[Artist]:
    result = await session.execute(
        select(Artist)
        .join(TrackArtist, TrackArtist.artist_id == Artist.id)
        .join(CollectionTrack, CollectionTrack.track_id == TrackArtist.track_id)
        .where(CollectionTrack.collection_id == col_id)
        .order_by(CollectionTrack.position)
    )
    return list(dict.fromkeys(result.scalars().all()))  # без повторов, порядок как в альбоме

# Все исполнители одного трека
async def track_artists(session: AsyncSession, track_id: int) -> list[Artist]:
    result = await session.execute(
        select(Artist)
        .join(TrackArtist, TrackArtist.artist_id == Artist.id)
        .where(TrackArtist.track_id == track_id)
        .order_by(Artist.id)
    )
    return list(result.scalars().all())


# ====================================================================
#  ИЗБРАННОЕ (заготовка, в main.py пока не используется)
# ====================================================================

# Добавить в избранное
async def add_favorite(session: AsyncSession, user_id: int, track_id: int) -> None:
    exists = await session.get(Favorite, (user_id, track_id))
    if exists is None:
        session.add(Favorite(user_id=user_id, track_id=track_id))
        await session.commit()


# Убрать из избранного
async def remove_favorite(session: AsyncSession, user_id: int, track_id: int) -> None:
    fav = await session.get(Favorite, (user_id, track_id))
    if fav is not None:
        await session.delete(fav)
        await session.commit()


# Список избранного, новые сверху
async def list_favorites(session: AsyncSession, user_id: int) -> list[Track]:
    result = await session.execute(
        select(Track)
        .join(Favorite, Favorite.track_id == Track.id)
        .where(Favorite.user_id == user_id)
        .order_by(Favorite.added_at.desc())
    )
    return list(result.scalars().all())