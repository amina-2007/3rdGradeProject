import asyncio  # НОВОЕ: для блокировки при создании исполнителей

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models import Artist, Collection, CollectionTrack, Favorite, Track, User

# Во всех функциях есть user_id: это защита, чтобы пользователь не мог открыть/изменить чужое
# (id в кнопках можно подделать). Внешние ключи в SQLite по умолчанию не работают,
# поэтому связанные строки (collection_tracks, favorites) чистим вручную.

# НОВОЕ: если пачка треков в новый альбом обрабатывается параллельно, несколько хендлеров
# одновременно захотят создать одного и того же исполнителя. Блокировка не даёт создать дубли.
_artist_lock = asyncio.Lock()

# ---------------------------------------------------------------------------
# Пользователи
# ---------------------------------------------------------------------------

async def upsert_user(session: AsyncSession, user_id: int, username: str | None) -> None:
    user = await session.get(User, user_id)
    if user is None:
        session.add(User(id=user_id, username=username))
    else:
        user.username = username
    try:
        await session.commit()
    except IntegrityError:
        # если пачка файлов от нового пользователя обрабатывается параллельно,
        # пользователя может успеть создать соседний хендлер - это не ошибка
        await session.rollback()

# ---------------------------------------------------------------------------
# Треки
# ---------------------------------------------------------------------------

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
    existing = result.scalars().first()
    if existing is not None:
        return existing  # такой файл уже есть - новый не создаём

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
    return track

async def list_tracks(session: AsyncSession, user_id: int) -> list[Track]:
    result = await session.execute(
        select(Track).where(Track.user_id == user_id).order_by(Track.id)
    )
    return list(result.scalars().all())

async def get_track(session: AsyncSession, track_id: int, user_id: int) -> Track | None:
    result = await session.execute(
        select(Track).where(Track.id == track_id, Track.user_id == user_id)
    )
    return result.scalar_one_or_none()

async def delete_track(session: AsyncSession, track_id: int, user_id: int) -> bool:
    track = await get_track(session, track_id, user_id)
    if track is None:
        return False
    await session.execute(delete(CollectionTrack).where(CollectionTrack.track_id == track_id))
    await session.execute(delete(Favorite).where(Favorite.track_id == track_id))
    await session.execute(delete(Track).where(Track.id == track_id))
    await session.commit()
    return True

# ---------------------------------------------------------------------------
# Альбомы и плейлисты
# ---------------------------------------------------------------------------

async def create_collection(session: AsyncSession, user_id: int, kind: str, name: str) -> Collection:
    col = Collection(user_id=user_id, kind=kind, name=name)
    session.add(col)
    await session.commit()
    await session.refresh(col)
    return col

async def get_collection(session: AsyncSession, col_id: int, user_id: int) -> Collection | None:
    result = await session.execute(
        select(Collection).where(Collection.id == col_id, Collection.user_id == user_id)
    )
    return result.scalar_one_or_none()

async def list_collections(session: AsyncSession, user_id: int, kind: str) -> list[tuple[Collection, int]]:
    """Коллекции одного вида вместе с количеством треков: [(коллекция, N), ...]."""
    result = await session.execute(
        select(Collection, func.count(CollectionTrack.track_id))
        .outerjoin(CollectionTrack, CollectionTrack.collection_id == Collection.id)
        .where(Collection.user_id == user_id, Collection.kind == kind)
        .group_by(Collection.id)
        .order_by(Collection.id)
    )
    return [(c, n) for c, n in result.all()]

async def collection_tracks(session: AsyncSession, col_id: int) -> list[Track]:
    """Треки коллекции по порядку. Права на коллекцию проверяйте через get_collection заранее."""
    result = await session.execute(
        select(Track)
        .join(CollectionTrack, CollectionTrack.track_id == Track.id)
        .where(CollectionTrack.collection_id == col_id)
        .order_by(CollectionTrack.position, Track.id)
    )
    return list(result.scalars().all())

async def collection_size(session: AsyncSession, col_id: int) -> int:
    result = await session.execute(
        select(func.count()).select_from(CollectionTrack).where(CollectionTrack.collection_id == col_id)
    )
    return result.scalar_one()

async def add_to_collection(session: AsyncSession, col: Collection, track: Track) -> None:
    """col должна быть получена в этой же session. Повторное добавление игнорируется."""
    if await session.get(CollectionTrack, (col.id, track.id)) is None:
        last = await session.execute(
            select(func.max(CollectionTrack.position)).where(CollectionTrack.collection_id == col.id)
        )
        session.add(CollectionTrack(collection_id=col.id, track_id=track.id, position=(last.scalar() or 0) + 1))
        await session.commit()

    # ИЗМЕНЕНО: исполнитель альбома теперь отдельная сущность. Если у альбома его ещё нет,
    # берём исполнителя первого трека, у которого он указан (находим существующего по имени или создаём).
    if col.kind == "album" and col.artist_id is None and track.performer:
        await session.refresh(col)  # другой хендлер мог только что назначить исполнителя
        if col.artist_id is None:
            artist = await get_or_create_artist(session, col.user_id, track.performer)
            col.artist_id = artist.id
            await session.commit()

async def remove_from_collection(session: AsyncSession, col_id: int, track_id: int, user_id: int) -> None:
    """Убирает только ссылку; сам трек остаётся в библиотеке."""
    if await get_collection(session, col_id, user_id) is None:
        return
    await session.execute(
        delete(CollectionTrack).where(
            CollectionTrack.collection_id == col_id, CollectionTrack.track_id == track_id
        )
    )
    await session.commit()

async def update_collection(session: AsyncSession, col_id: int, user_id: int, name: str) -> None:
    """ИЗМЕНЕНО: теперь меняет только название (исполнитель меняется через set_album_artist)."""
    col = await get_collection(session, col_id, user_id)
    if col is not None:
        col.name = name
        await session.commit()

async def delete_collection(session: AsyncSession, col_id: int, user_id: int) -> None:
    """Удаляет коллекцию, треки остаются в библиотеке."""
    if await get_collection(session, col_id, user_id) is None:
        return
    await session.execute(delete(CollectionTrack).where(CollectionTrack.collection_id == col_id))
    await session.execute(delete(Collection).where(Collection.id == col_id))
    await session.commit()

# ---------------------------------------------------------------------------
# НОВОЕ: исполнители
# ---------------------------------------------------------------------------

async def _find_artist(session: AsyncSession, user_id: int, name: str) -> Artist | None:
    """Поиск по имени без учёта регистра. Сравниваем в Python: lower() в SQLite не знает кириллицу."""
    result = await session.execute(select(Artist).where(Artist.user_id == user_id))
    key = name.strip().casefold()
    return next((a for a in result.scalars().all() if a.name.casefold() == key), None)

async def get_or_create_artist(session: AsyncSession, user_id: int, name: str) -> Artist:
    name = name.strip()[:64]
    async with _artist_lock:
        artist = await _find_artist(session, user_id, name)
        if artist is None:
            artist = Artist(user_id=user_id, name=name)
            session.add(artist)
            await session.commit()
            await session.refresh(artist)
        return artist

async def get_artist(session: AsyncSession, artist_id: int, user_id: int) -> Artist | None:
    result = await session.execute(
        select(Artist).where(Artist.id == artist_id, Artist.user_id == user_id)
    )
    return result.scalar_one_or_none()

async def list_artists(session: AsyncSession, user_id: int) -> list[tuple[Artist, int]]:
    """Исполнители с числом альбомов: [(исполнитель, N), ...]. Исполнители без альбомов не показываются."""
    result = await session.execute(
        select(Artist, func.count(Collection.id))
        .join(Collection, Collection.artist_id == Artist.id)
        .where(Artist.user_id == user_id)
        .group_by(Artist.id)
        .order_by(Artist.name)
    )
    return [(a, n) for a, n in result.all()]

async def artist_albums(session: AsyncSession, artist_id: int) -> list[Collection]:
    result = await session.execute(
        select(Collection).where(Collection.artist_id == artist_id).order_by(Collection.id)
    )
    return list(result.scalars().all())

async def artist_tracks(session: AsyncSession, artist_id: int) -> list[Track]:
    """Все треки всех альбомов исполнителя (альбом за альбомом, внутри - по порядку альбома)."""
    result = await session.execute(
        select(Track)
        .join(CollectionTrack, CollectionTrack.track_id == Track.id)
        .join(Collection, Collection.id == CollectionTrack.collection_id)
        .where(Collection.artist_id == artist_id)
        .order_by(Collection.id, CollectionTrack.position, Track.id)
    )
    seen, tracks = set(), []
    for t in result.scalars().all():  # трек может лежать в двух альбомах одного исполнителя - берём один раз
        if t.id not in seen:
            seen.add(t.id)
            tracks.append(t)
    return tracks

async def set_album_artist(session: AsyncSession, col_id: int, user_id: int, name: str) -> None:
    """Задаёт исполнителя альбому по имени (найдёт существующего или создаст). "-" или пусто - убрать."""
    col = await get_collection(session, col_id, user_id)
    if col is None or col.kind != "album":
        return
    name = name.strip()
    if name in ("", "-"):
        col.artist_id = None
    else:
        col.artist_id = (await get_or_create_artist(session, user_id, name)).id
    await session.commit()

async def rename_artist(session: AsyncSession, artist_id: int, user_id: int, new_name: str) -> Artist | None:
    """Переименовывает исполнителя. Если исполнитель с таким именем уже есть, альбомы
    переносятся к нему, а этот удаляется (слияние дублей). Возвращает итогового исполнителя."""
    artist = await get_artist(session, artist_id, user_id)
    if artist is None:
        return None
    new_name = new_name.strip()[:64]
    if not new_name:
        return artist
    other = await _find_artist(session, user_id, new_name)
    if other is not None and other.id != artist.id:
        await session.execute(
            update(Collection).where(Collection.artist_id == artist.id).values(artist_id=other.id)
        )
        await session.execute(delete(Artist).where(Artist.id == artist.id))
        await session.commit()
        return other
    artist.name = new_name
    await session.commit()
    return artist

async def delete_artist(session: AsyncSession, artist_id: int, user_id: int) -> None:
    """Удаляет исполнителя; его альбомы остаются, просто без исполнителя."""
    if await get_artist(session, artist_id, user_id) is None:
        return
    await session.execute(
        update(Collection).where(Collection.artist_id == artist_id).values(artist_id=None)
    )
    await session.execute(delete(Artist).where(Artist.id == artist_id))
    await session.commit()

# ---------------------------------------------------------------------------
# Избранное (пока не используется в боте, оставлено как было)
# ---------------------------------------------------------------------------

async def add_favorite(session: AsyncSession, user_id: int, track_id: int) -> None:
    exists = await session.get(Favorite, (user_id, track_id))
    if exists is None:
        session.add(Favorite(user_id=user_id, track_id=track_id))
        await session.commit()


async def remove_favorite(session: AsyncSession, user_id: int, track_id: int) -> None:
    fav = await session.get(Favorite, (user_id, track_id))
    if fav is not None:
        await session.delete(fav)
        await session.commit()


async def list_favorites(session: AsyncSession, user_id: int) -> list[Track]:
    result = await session.execute(
        select(Track)
        .join(Favorite, Favorite.track_id == Track.id)
        .where(Favorite.user_id == user_id)
        .order_by(Favorite.added_at.desc())
    )
    return list(result.scalars().all())
