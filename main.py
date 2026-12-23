import asyncio
import json
import os
import random  # НОВОЕ: для перемешивания треков

from aiogram import Bot, Dispatcher, F
from aiogram.types import (  # ИЗМЕНЕНО: добавлены типы для кнопок, колбэков и реакций
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, InputMediaAudio,
    ReactionTypeEmoji,
)
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext  # НОВОЕ: FSM нужен для "режимов" (ждём название, принимаем треки)
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramBadRequest


from config import token #добавятся эти
#from database import SessionLocal, init_db
#import models  # noqa: F401
#import repository as repo

bot = Bot(token)
dp = Dispatcher()  # по умолчанию хранилище состояний MemoryStorage (сбрасывается при перезапуске бота)

PAGE_SIZE = 8  # НОВОЕ: сколько треков на одной странице списка
# ---------------------------------------------------------------------------
# ХРАНИЛИЩЕ (json)
# ---------------------------------------------------------------------------
#эти функции тоже уйдут тк заменятся репозиторием

# ИЗМЕНЕНО: новый файл и новая структура. Старый messages.json (плоский список) можно удалить.
# Структура:
# {"<user_id>": {"tracks": [{id, file_id, file_unique_id, title, performer}],
#                "collections": [{id, kind, name, artist, track_ids}]}}
# kind: "album" | "playlist". Треки хранятся один раз, коллекции хранят только их id.
DATA_FILE = "library.json"

def load_data() -> dict:  # ИЗМЕНЕНО: было load_messages (возвращало список)
    if not os.path.exists(DATA_FILE):
        return {}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}

def save_data(data: dict):  # ИЗМЕНЕНО: вместо save_message; сохраняет весь словарь целиком
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

# Паттерн во всех хендлерах: data = load_data() -> меняем -> save_data(data).
# Между чтением и записью нет await, поэтому два сообщения друг друга не затрут (блокировка не нужна).

#до сюда

# НОВОЕ: маленькие помощники для работы со структурой

def get_user(data: dict, user_id: int) -> dict:
    """Возвращает данные пользователя, создавая пустые при первом обращении."""
    return data.setdefault(str(user_id), {"tracks": [], "collections": []})

def next_id(items: list) -> int:
    return max((x["id"] for x in items), default=0) + 1

def find_track(u: dict, track_id: int):
    return next((t for t in u["tracks"] if t["id"] == track_id), None)

def find_col(u: dict, col_id: int):
    return next((c for c in u["collections"] if c["id"] == col_id), None)

def col_tracks(u: dict, col: dict) -> list:
    """Треки коллекции в её порядке (битые ссылки пропускаем)."""
    tracks = (find_track(u, tid) for tid in col["track_ids"])
    return [t for t in tracks if t]

def track_label(t: dict) -> str:
    text = f"{t['performer']} — {t['title']}" if t["performer"] else t["title"]
    return text[:45]

def add_track(u: dict, audio) -> dict:
    """Кладёт трек в библиотеку. Дубликат (тот же file_unique_id) не создаётся, вернётся старый."""
    for t in u["tracks"]:
        if t["file_unique_id"] == audio.file_unique_id:
            return t
    track = {
        "id": next_id(u["tracks"]),
        "file_id": audio.file_id,
        "file_unique_id": audio.file_unique_id,
        "title": audio.title or audio.file_name or "Без названия",
        "performer": audio.performer,
    }
    u["tracks"].append(track)
    return track

def add_to_collection(col: dict, track: dict):
    if track["id"] not in col["track_ids"]:
        col["track_ids"].append(track["id"])
    # исполнитель альбома берётся с первого трека, дальше можно править вручную
    if col["kind"] == "album" and not col["artist"] and track["performer"]:
        col["artist"] = track["performer"]

# ---------------------------------------------------------------------------
# НОВОЕ: состояния (FSM) и мелкие помощники для интерфейса
# ---------------------------------------------------------------------------

class CreateFlow(StatesGroup):
    name = State()      # ждём название новой коллекции

class Uploading(StatesGroup):
    tracks = State()    # присланные аудио добавляются в коллекцию (до нажатия "Готово")

class EditCol(StatesGroup):
    value = State()     # ждём новое название/исполнителя (какое поле, лежит в state data)

def b(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)  # callback_data <= 64 байта, поэтому только короткие id

def kb(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows])

async def render(target, text: str, markup=None):
    if isinstance(target, CallbackQuery):
        if target.message is None or not isinstance(target.message, Message):
            await target.answer()
            return
        try:
            await target.message.edit_text(text, reply_markup=markup)
        except TelegramBadRequest:
            pass
        await target.answer()
    else:
        await target.answer(text, reply_markup=markup)
# ---------------------------------------------------------------------------
# НОВОЕ: экраны (каждый принимает Message или CallbackQuery)
# ---------------------------------------------------------------------------

async def show_menu(target):
    await render(target, "Твоя библиотека:", kb(
        [b("🎵 Все треки", "page:0:0")],
        [b("💿 Альбомы", "kinds:album"), b("📋 Плейлисты", "kinds:playlist")],
    ))

async def show_kinds(target, kind: str):
    u = get_user(load_data(), target.from_user.id)
    cols = [c for c in u["collections"] if c["kind"] == kind]
    title = "💿 Альбомы" if kind == "album" else "📋 Плейлисты"
    rows = [[b(f"{c['name']} ({len(c['track_ids'])})", f"col:{c['id']}")] for c in cols]
    rows.append([b("➕ Создать", f"new:{kind}")])
    rows.append([b("⬅ Назад", "menu")])
    await render(target, title if cols else f"{title}\n\nПока пусто.", kb(*rows))

async def show_collection(target, col_id: int):
    u = get_user(load_data(), target.from_user.id)
    col = find_col(u, col_id)
    if not col:
        return await show_menu(target)
    icon = "💿" if col["kind"] == "album" else "📋"
    text = f"{icon} {col['name']}\n"
    if col["kind"] == "album":
        text += f"Исполнитель: {col['artist'] or '—'}\n"
    text += f"Треков: {len(col['track_ids'])}"
    edit_row = [b("✏ Название", f"edit:name:{col_id}")]
    if col["kind"] == "album":
        edit_row.append(b("✏ Исполнитель", f"edit:artist:{col_id}"))
    await render(target, text, kb(
        [b("▶ Отправить", f"send:{col_id}"), b("🔀 Перемешать", f"shuf:{col_id}")],
        [b("➕ Добавить треки", f"add:{col_id}"), b("🎵 Треки", f"page:{col_id}:0")],
        edit_row,
        [b("❌ Удалить", f"delc:{col_id}"), b("⬅ Назад", f"kinds:{col['kind']}")],
    ))

async def show_tracks(target, col_id: int, page: int = 0):
    """Список треков с пагинацией. col_id == 0 - вся библиотека ("Все треки")."""
    u = get_user(load_data(), target.from_user.id)
    if col_id == 0:
        tracks, title, back = u["tracks"], "🎵 Все треки", "menu"
    else:
        col = find_col(u, col_id)
        if not col:
            return await show_menu(target)
        tracks, title, back = col_tracks(u, col), col["name"], f"col:{col_id}"

    pages = max(1, -(-len(tracks) // PAGE_SIZE))  # округление вверх
    page = min(max(page, 0), pages - 1)
    rows = [[b(track_label(t), f"trk:{t['id']}:{col_id}")]
            for t in tracks[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]]

    nav = []
    if page > 0:
        nav.append(b("◀", f"page:{col_id}:{page - 1}"))
    nav.append(b(f"{page + 1}/{pages}", "noop"))
    if page < pages - 1:
        nav.append(b("▶", f"page:{col_id}:{page + 1}"))
    rows.append(nav)
    if col_id == 0:  # у коллекций эти кнопки есть на её собственном экране
        rows.append([b("▶ Отправить все", "send:0"), b("🔀 Перемешать", "shuf:0")])
    rows.append([b("⬅ Назад", back)])
    await render(target, title if tracks else f"{title}\n\nПока пусто.", kb(*rows))

async def show_track(target, track_id: int, col_id: int):
    u = get_user(load_data(), target.from_user.id)
    t = find_track(u, track_id)
    if not t:
        return await show_tracks(target, col_id)
    rows = [[b("▶ Получить", f"get:{track_id}")]]
    if col_id:
        rows.append([b("➖ Убрать из коллекции", f"rm:{track_id}:{col_id}")])
    rows.append([b("🗑 Удалить из библиотеки", f"delt:{track_id}:{col_id}")])
    rows.append([b("⬅ Назад", f"page:{col_id}:0")])
    await render(target, track_label(t), kb(*rows))

def upload_text(col: dict) -> str:
    return (f"Присылай треки в «{col['name']}».\n"
            f"Сейчас в коллекции: {len(col['track_ids'])}\n\n"
            f"Когда закончишь, нажми «Готово».")

async def start_create(target, state: FSMContext, kind: str):
    """Общий старт создания (используется и командой, и кнопкой)."""
    await state.clear()
    await state.set_state(CreateFlow.name)
    await state.update_data(kind=kind)
    word = "альбома" if kind == "album" else "плейлиста"
    await render(target, f"Напиши название {word} (или /library для отмены):")

# ---------------------------------------------------------------------------
# КОМАНДЫ
# ---------------------------------------------------------------------------

@dp.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):  # ИЗМЕНЕНО: добавлен state, чтобы сбрасывать режимы

    await state.clear()
    await message.answer(  # ИЗМЕНЕНО: текст
        "Привет! Пришли мне аудиофайл, и я его сохраню.\n"
        "/library - твоя библиотека, альбомы и плейлисты."
    )

# ИЗМЕНЕНО: /list теперь открывает меню библиотеки (/list оставлен как псевдоним, можно убрать)
@dp.message(Command("library", "list"))
async def cmd_library(message: Message, state: FSMContext):
    await state.clear()  # заодно работает как "отмена" любого режима
    await show_menu(message)

@dp.message(Command("new_album"))  # НОВОЕ
async def cmd_new_album(message: Message, state: FSMContext):
    await start_create(message, state, "album")

@dp.message(Command("new_playlist"))  # НОВОЕ
async def cmd_new_playlist(message: Message, state: FSMContext):
    await start_create(message, state, "playlist")

# ---------------------------------------------------------------------------
# ПРИЁМ АУДИО
# ---------------------------------------------------------------------------

# НОВОЕ: режим загрузки в коллекцию. ВАЖНО: должен стоять ВЫШЕ общего F.audio,
# иначе общий хендлер перехватит сообщение первым.
@dp.message(Uploading.tracks, F.audio)
async def handle_audio_to_collection(message: Message, state: FSMContext):
    assert message.from_user is not None
    assert message.audio is not None
    st = await state.get_data()
    data = load_data()
    u = get_user(data, message.from_user.id)
    col = find_col(u, st["col_id"])
    if not col:  # коллекцию успели удалить
        await state.clear()
        return await message.answer("Коллекция не найдена.")
    add_to_collection(col, add_track(u, message.audio))
    save_data(data)
    # вместо "трек добавлен" на каждый файл просто обновляем счётчик в одном сообщении
    try:
        await bot.edit_message_text(
            upload_text(col), chat_id=message.chat.id, message_id=st["status_id"],
            reply_markup=kb([b("✅ Готово", f"done:{col['id']}")]),
        )
    except TelegramBadRequest:
        pass

@dp.message(F.audio)
async def handle_audio(message: Message):  # обычный режим: молча сохраняем в библиотеку

    assert message.from_user is not None;
    assert message.audio is not None;

    # ИЗМЕНЕНО: вместо save_message(...) - сохраняем трек в новую структуру
    data = load_data()
    u = get_user(data, message.from_user.id)
    add_track(u, message.audio)
    save_data(data)

    # ИЗМЕНЕНО: вместо "Трек сохранён!" на каждый файл - реакция 👍 (не спамит при пачке файлов)
    try:
        await message.react([ReactionTypeEmoji(emoji="👍")])
    except Exception:  # старая версия aiogram / реакции недоступны - тогда обычный ответ
        await message.answer("Трек сохранён!")

# ---------------------------------------------------------------------------
# НОВОЕ: ТЕКСТОВЫЙ ВВОД В РЕЖИМАХ (регистрируются раньше fallback)
# ---------------------------------------------------------------------------

@dp.message(CreateFlow.name, F.text)
async def create_name(message: Message, state: FSMContext):
    assert message.from_user is not None
    assert message.text is not None
    kind = (await state.get_data())["kind"]
    data = load_data()
    u = get_user(data, message.from_user.id)
    col = {
        "id": next_id(u["collections"]),
        "kind": kind,
        "name": message.text.strip()[:64],
        "artist": None,  # для альбома заполнится с первого трека с исполнителем
        "track_ids": [],
    }
    u["collections"].append(col)
    save_data(data)
    # сразу включаем режим загрузки: одно сообщение со счётчиком и кнопкой "Готово"
    status = await message.answer(upload_text(col), reply_markup=kb([b("✅ Готово", f"done:{col['id']}")]))
    await state.set_state(Uploading.tracks)
    await state.update_data(col_id=col["id"], status_id=status.message_id)

@dp.message(EditCol.value, F.text)
async def edit_value(message: Message, state: FSMContext):
    assert message.from_user is not None
    assert message.text is not None
    st = await state.get_data()
    await state.clear()
    data = load_data()
    col = find_col(get_user(data, message.from_user.id), st["col_id"])
    if col:
        col[st["field"]] = message.text.strip()[:64]  # field: "name" или "artist"
        save_data(data)
    await show_collection(message, st["col_id"])

@dp.message()
async def fallback(message: Message):
    await message.answer("Пришли аудиофайл или используй /library") # дескать вместо list будет library но мы пока не углуюились в бред дипсика. смотрим issue

# ---------------------------------------------------------------------------
# НОВОЕ: ОБРАБОТЧИКИ КНОПОК
# ---------------------------------------------------------------------------

@dp.callback_query(F.data == "noop")  # кнопка-счётчик страниц
async def cb_noop(call: CallbackQuery):
    assert call.data is not None
    await call.answer()

@dp.callback_query(F.data == "menu")
async def cb_menu(call: CallbackQuery, state: FSMContext):
    assert call.data is not None
    await state.clear()
    await show_menu(call)

@dp.callback_query(F.data.startswith("kinds:"))
async def cb_kinds(call: CallbackQuery):
    assert call.data is not None
    await show_kinds(call, call.data.split(":")[1])

@dp.callback_query(F.data.startswith("new:"))
async def cb_new(call: CallbackQuery, state: FSMContext):
    assert call.data is not None
    await start_create(call, state, call.data.split(":")[1])

@dp.callback_query(F.data.startswith("col:"))
async def cb_col(call: CallbackQuery):
    assert call.data is not None
    await show_collection(call, int(call.data.split(":")[1]))

@dp.callback_query(F.data.startswith("page:"))
async def cb_page(call: CallbackQuery):
    assert call.data is not None
    _, col_id, page = call.data.split(":")
    await show_tracks(call, int(col_id), int(page))

@dp.callback_query(F.data.startswith("trk:"))
async def cb_trk(call: CallbackQuery):
    assert call.data is not None
    _, track_id, col_id = call.data.split(":")
    await show_track(call, int(track_id), int(col_id))

@dp.callback_query(F.data.startswith("get:"))
async def cb_get(call: CallbackQuery):
    assert call.data is not None
    u = get_user(load_data(), call.from_user.id)
    t = find_track(u, int(call.data.split(":")[1]))
    msg = call.message
    if t and isinstance(msg, Message):
        await msg.answer_audio(t["file_id"])
    await call.answer()

# --- отправка всей коллекции / библиотеки (send - по порядку, shuf - вперемешку)
@dp.callback_query(F.data.startswith(("send:", "shuf:")))
async def cb_send(call: CallbackQuery):
    assert call.data is not None
    action, col_id = call.data.split(":")
    col_id = int(col_id)
    u = get_user(load_data(), call.from_user.id)
    if col_id == 0:
        tracks = u["tracks"]
    else:
        col = find_col(u, col_id)
        tracks = col_tracks(u, col) if col else []
    file_ids = [t["file_id"] for t in tracks]
    if not file_ids:
        return await call.answer("Тут пока нет треков", show_alert=True)
    msg = call.message
    if not isinstance(msg, Message):
        return await call.answer("Сообщение недоступно", show_alert=True)
    if action == "shuf":
        random.shuffle(file_ids)
    await call.answer()
    for i in range(0, len(file_ids), 10):
        chunk = file_ids[i:i + 10]
        if len(chunk) == 1:
            await msg.answer_audio(chunk[0])
        else:
            await msg.answer_media_group([InputMediaAudio(media=f) for f in chunk])

# --- добавление треков в существующую коллекцию.
# Уже сохранённый трек можно просто прислать ещё раз: дубль не создастся, он только добавится в коллекцию.
@dp.callback_query(F.data.startswith("add:"))
async def cb_add(call: CallbackQuery, state: FSMContext):
    assert call.data is not None
    col_id = int(call.data.split(":")[1])
    u = get_user(load_data(), call.from_user.id)
    col = find_col(u, col_id)
    if not col:
        return await show_menu(call)
    msg = call.message
    if not isinstance(msg, Message):
        return await call.answer("Сообщение недоступно", show_alert=True)
    await state.update_data(col_id=col_id, status_id=msg.message_id)
    await render(call, upload_text(col), kb([b("✅ Готово", f"done:{col_id}")]))

@dp.callback_query(F.data.startswith("done:"))
async def cb_done(call: CallbackQuery, state: FSMContext):
    assert call.data is not None
    await state.clear()
    await show_collection(call, int(call.data.split(":")[1]))

# --- переименование / смена исполнителя
@dp.callback_query(F.data.startswith("edit:"))
async def cb_edit(call: CallbackQuery, state: FSMContext):
    assert call.data is not None
    _, field, col_id = call.data.split(":")
    await state.set_state(EditCol.value)
    await state.update_data(col_id=int(col_id), field=field)
    what = "новое название" if field == "name" else "исполнителя"
    await render(call, f"Напиши {what} (или /library для отмены):")

# --- убрать трек из коллекции (сам трек остаётся в библиотеке)
@dp.callback_query(F.data.startswith("rm:"))
async def cb_rm(call: CallbackQuery):
    assert call.data is not None
    _, track_id, col_id = call.data.split(":")
    data = load_data()
    col = find_col(get_user(data, call.from_user.id), int(col_id))
    if col and int(track_id) in col["track_ids"]:
        col["track_ids"].remove(int(track_id))
        save_data(data)
    await show_tracks(call, int(col_id))

# --- удалить трек из библиотеки совсем (с подтверждением, т.к. он пропадёт из всех коллекций)
@dp.callback_query(F.data.startswith("delt:"))
async def cb_delt(call: CallbackQuery):
    assert call.data is not None
    _, track_id, col_id = call.data.split(":")
    await render(call, "Удалить трек из библиотеки? Он пропадёт и из всех альбомов и плейлистов.", kb(
        [b("🗑 Да, удалить", f"delt_ok:{track_id}:{col_id}")],
        [b("⬅ Отмена", f"trk:{track_id}:{col_id}")],
    ))

@dp.callback_query(F.data.startswith("delt_ok:"))
async def cb_delt_ok(call: CallbackQuery):
    assert call.data is not None
    _, track_id, col_id = call.data.split(":")
    track_id = int(track_id)
    data = load_data()
    u = get_user(data, call.from_user.id)
    u["tracks"] = [t for t in u["tracks"] if t["id"] != track_id]
    for c in u["collections"]:  # чистим ссылки во всех коллекциях
        if track_id in c["track_ids"]:
            c["track_ids"].remove(track_id)
    save_data(data)
    await show_tracks(call, int(col_id))

# --- удаление коллекции (треки не затрагиваются)
@dp.callback_query(F.data.startswith("delc:"))
async def cb_delc(call: CallbackQuery):
    assert call.data is not None
    col_id = call.data.split(":")[1]
    await render(call, "Удалить коллекцию? Треки останутся в библиотеке.", kb(
        [b("❌ Да, удалить", f"delc_ok:{col_id}")],
        [b("⬅ Отмена", f"col:{col_id}")],
    ))

@dp.callback_query(F.data.startswith("delc_ok:"))
async def cb_delc_ok(call: CallbackQuery):
    assert call.data is not None
    col_id = int(call.data.split(":")[1])
    data = load_data()
    u = get_user(data, call.from_user.id)
    col = find_col(u, col_id)
    kind = col["kind"] if col else "playlist"
    u["collections"] = [c for c in u["collections"] if c["id"] != col_id]
    save_data(data)
    await show_kinds(call, kind)

@dp.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Отменено.")
    await show_menu(message)

@dp.message(Command("menu"))
async def cmd_menu(message: Message, state: FSMContext):
    await state.clear()
    await show_menu(message)

@dp.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(
        "/library — библиотека\n"
        "/new_album — создать альбом\n"
        "/new_playlist — создать плейлист\n"
        "/cancel — отменить действие"
    )

async def main():
    #await init_db() просто создаст бд
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())