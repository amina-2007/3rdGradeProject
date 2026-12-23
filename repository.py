from sqlalchemy import delete, select; 
from sqlalchemy.ext.asyncio import AsyncSession;

from models import Favorite, Track, User;

# РАЗОБРАТЬ 
async def upsert_user(session: AsyncSession, user_id: int, username: str | None) -> None:
    user = await session.get(User, user_id); 
    if user is None:
        session.add(User(id=user_id, username=username)); 
    else:
        user.username = username; 
    await session.commit(); 

#ТОЖЕ РАЗОБРАТТ НО ЭТО ДОБАВЛЯЕТ ТРЕК Ы БД
async def add_track(
    session: AsyncSession,
    user_id: int,
    title: str,
    performer: str | None,
    duration: int | None,
    file_id: str,
    file_unique_id: str,
) -> Track:
    track = Track(
        user_id=user_id,
        title=title,
        performer=performer,
        duration=duration,
        file_id=file_id,
        file_unique_id=file_unique_id,
    )
    session.add(track); 
    await session.commit(); 
    await session.refresh(track); 
    return track; 

# Возвращает список тнеков
async def list_tracks(session: AsyncSession, user_id: int) -> list[Track]:
    result = await session.execute(
        select(Track)
        .where(Track.user_id == user_id)
        .order_by(Track.added_at.desc(), Track.id.desc())
    ); 
    return list(result.scalars().all()); 

#получат трек
async def get_track(session: AsyncSession, track_id: int, user_id: int) -> Track | None:
    result = await session.execute(
        select(Track).where(Track.id == track_id, Track.user_id == user_id)
    ); 
    return result.scalar_one_or_none(); 

# английский а1+linq
async def delete_track(session: AsyncSession, track_id: int, user_id: int) -> bool:
    result = await session.execute(
        delete(Track).where(Track.id == track_id, Track.user_id == user_id)
    ); 
    await session.commit(); 
    return result.rowcount > 0; 


async def add_favorite(session: AsyncSession, user_id: int, track_id: int) -> None:
    exists = await session.get(Favorite, (user_id, track_id)); 
    if exists is None:
        session.add(Favorite(user_id=user_id, track_id=track_id)); 
        await session.commit(); 


async def remove_favorite(session: AsyncSession, user_id: int, track_id: int) -> None:
    fav = await session.get(Favorite, (user_id, track_id)); 
    if fav is not None:
        await session.delete(fav); 
        await session.commit(); 


async def list_favorites(session: AsyncSession, user_id: int) -> list[Track]:
    result = await session.execute(
        select(Track)
        .join(Favorite, Favorite.track_id == Track.id)
        .where(Favorite.user_id == user_id)
        .order_by(Favorite.added_at.desc())
    ); 
    return list(result.scalars().all()); 