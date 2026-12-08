import asyncio
import json # ПРИ миграции на бд строки 2 и 3 убрать
import os

from aiogram import Bot, Dispatcher, F
from aiogram.types import Message
from aiogram.filters import Command


from config import token #добавятся эти
#from database import SessionLocal, init_db
#import models  # noqa: F401
#import repository as repo

bot = Bot(token)
dp = Dispatcher()

#эти две функции тоже уйдут тк заменятся репозиторием
DATA_FILE = "messages.json"

def load_messages() -> list:
    if not os.path.exists(DATA_FILE):
        return []
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return []

def save_message(user_id: int, username: str, file_id: str):
    messages = load_messages()
    messages.append({
        "user_id": user_id,
        "username": username,
        "file_id": file_id,
    })
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(messages, f, ensure_ascii=False, indent=2)

#до сюда

@dp.message(Command("start"))
async def cmd_start(message: Message):

 #assert message.from_user is not None
 #  async with SessionLocal() as session:
  #      await repo.upsert_user(session, message.from_user.id, message.from_user.username)


    await message.answer("Привет! Пришли мне аудиофайл, и я его сохраню. /list покажет твои треки.")

@dp.message(Command("list"))
async def cmd_list(message: Message):


    assert message.from_user is not None

    
    tracks = [m for m in load_messages() if m["user_id"] == message.from_user.id]#а эта удалитчя
    #async with SessionLocal() as session:
      #  tracks = await repo.list_tracks(session, message.from_user.id)

    if not tracks:
        await message.answer("Пока пусто.")
        return
    
       # lines = []
    for t in tracks:
        await message.answer_audio(t["file_id"])

        #zamen na^
         # performer = t.performer or "Неизвестный исполнитель"
      #  lines.append(f"• {performer} — {t.title}")
   # await message.answer("Твои треки:\n\n" + "\n".join(lines)) 
   #но я закомментировала в модели исполнителя и название потому что не уверена надо ли оно пока вообще

@dp.message(F.audio)
async def handle_audio(message: Message):


    assert message.from_user is not None; 
    assert message.audio is not None; 

 #async with SessionLocal() as session:
      #  await repo.upsert_user(session, message.from_user.id, message.from_user.username)
      #  track = await repo.add_track(
        #    session,
        #    user_id=message.from_user.id,
         #   title=message.audio.title or message.audio.file_name or "Без названия",
         #   performer=message.audio.performer,
          #  duration=message.audio.duration,
          #  file_id=message.audio.file_id,
          #  file_unique_id=message.audio.file_unique_id,
       # )

    #await message.answer(
     #   f"Сохранено: {track.performer or 'Неизвестный'} — {track.title}"
   # )

    save_message(
        message.from_user.id,
        message.from_user.username or "no_username",
        message.audio.file_id,
    )
    await message.answer("Трек сохранён!") #100-105 might be deleted

@dp.message()
async def fallback(message: Message):
    await message.answer("Пришли аудиофайл или используй /list") # дескать вместо list будет library но мы пока не углуюились в бред дипсика. смотрим issue

async def main():
    #await init_db() просто создаст бд
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
