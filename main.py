# ====================================================================
#  main.py — сам бот: команды, кнопки, экраны
#
#  КАК ВСЁ УСТРОЕНО
#    config.py      токен бота
#    database.py    подключение к базе
#    models.py      таблицы
#    repository.py  запросы к базе
#    main.py        общение с пользователем
#
#  Путь нажатия: кнопка -> обработчик cb_... -> функция show_... ->
#  repository -> база -> новый текст и кнопки в том же сообщении.
#
#  КОМАНДЫ
#    /start /menu /list   главное меню
#    /new_album           создать альбом
#    /new_playlist        создать плейлист
#    /cancel              отменить ввод
#
#  КНОПКИ (callback_data — скрытая строка внутри кнопки)
#    menu                  главное меню
#    kinds:ТИП / new:ТИП   список / создание (album или playlist)
#    col:ID                экран коллекции
#    add:ID / done:ID      начать / закончить добавление треков
#    edit:ID               переименовать коллекцию
#    delc:ID / delc_ok:ID  удалить коллекцию / подтвердить
#    page:COL:N            страница списка треков
#    trk:TRACK:COL         карточка трека
#    get:TRACK             получить файл
#    ly / lye / lyd        показать / изменить / удалить текст песни
#    rm:TRACK:COL          убрать из коллекции
#    delt / delt_ok        удалить из библиотеки / подтвердить
#    send:COL / shuf:COL   отправить по порядку / перемешать
#    artists:N             страница списка исполнителей
#    ar:ID:ОТКУДА          вкладка исполнителя
#    noop                  счётчик страниц, ничего не делает
#
#  COL везде значит: 0 = все треки, >0 = коллекция, <0 = исполнитель
#
#  async / await: пока одна функция ждёт Telegram или базу,
#  бот может заниматься другими пользователями.
# ====================================================================

import asyncio
import random

from aiogram import Bot, Dispatcher, F
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, InputMediaAudio,
    ReactionTypeEmoji,
    BotCommand
)
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext  # однажды пойму кто такой этот ваш фсм
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.exceptions import TelegramBadRequest


from config import token
from database import SessionLocal, init_db
import repository as repo

# bot отправляет запросы в Telegram, dp (диспетчер) раздаёт входящее по обработчикам
bot = Bot(token)
# апдейты одного юзера обрабатываются строго по очереди - иначе пачка треков сохраняется вразнобой
dp = Dispatcher(events_isolation=SimpleEventIsolation())

PAGE_SIZE = 10  # число треков на странице списка (оставлю 10 тк ну паки тг)

# ====================================================================
#  ПОМОЩНИКИ
# ====================================================================

# Подпись трека на кнопке: "Исполнитель — Название", не длиннее 45 символов
def track_label(t) -> str:
    text = f"{t.performer} — {t.title}" if t.performer else t.title
    return text[:45]

# Достаёт данные из присланного аудио и сохраняет в библиотеку
async def save_audio(session, message: Message):
    assert message.from_user is not None
    assert message.audio is not None
    a = message.audio
    await repo.upsert_user(session, message.from_user.id, message.from_user.username)
    return await repo.add_track(
        session,
        user_id=message.from_user.id,
        title=a.title or a.file_name or "Без названия",
        performer=a.performer,
        duration=a.duration,
        file_id=a.file_id,
        file_unique_id=a.file_unique_id,
    )

# ФСМ жуть

# Состояния (FSM) — это память бота о том, чего он сейчас ждёт от пользователя.
# state.set_state включает режим, state.clear выключает,
# update_data / get_data хранят мелкие заметки (например id коллекции)
class CreateFlow(StatesGroup):
    name = State()      # ждём название новой коллекции

class Uploading(StatesGroup):
    tracks = State()    # присланные аудио добавляются в коллекцию (до нажатия "Готово")

class EditCol(StatesGroup):
    value = State()     # ждём новый текст; что именно меняем - лежит в state data (поле field)

# Короткий способ создать одну кнопку
def b(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)  # callback_data <= 64 байта, поэтому только короткие id

# Собирает клавиатуру: каждый аргумент — один ряд кнопок
def kb(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows])

# куда ведёт "Назад" со страницы исполнителя: {user_id: {artist_id: callback_data}}
artist_back: dict[int, dict[int, str]] = {}

# Запоминает, откуда открыли исполнителя, чтобы "Назад" вернуло туда
def remember_back(user_id: int, artist_id: int, origin: str):
    # chain — путь пользователя по исполнителям: {id исполнителя: куда вернуться}
    chain = artist_back.setdefault(user_id, {})
    if not (origin.startswith("trk:") and origin.split(":")[-1].startswith("-")):
        chain.clear()  # пришли не из вкладки исполнителя - начинаем путь заново
    chain.setdefault(artist_id, origin)  # не перезаписываем, иначе "Назад" может зациклиться

# Кнопки исполнителей по две в ряд
def artist_rows(artists, origin: str, col_id: int = 0) -> list:
    # если это карточка трека внутри вкладки этого же исполнителя, просто возвращаемся в неё
    buttons = [b(f"🎤 {a.name}"[:40], f"page:{col_id}:0" if col_id == -a.id else f"ar:{a.id}:{origin}")
               for a in artists[:20]]  # чтобы клавиатура не разрослась
    return [buttons[i:i + 2] for i in range(0, len(buttons), 2)]

# Показывает экран. Если нажали кнопку — меняет текущее сообщение,
# если пришла команда или текст — отправляет новое
async def render(target, text: str, markup=None):
    if isinstance(target, CallbackQuery):
        if target.message is None or not isinstance(target.message, Message):
            # answer() убирает "часики" на нажатой кнопке
            await target.answer()
            return
        # Telegram ругается, если новый текст не отличается от старого, — это не страшно
        try:
            await target.message.edit_text(text, reply_markup=markup)
        except TelegramBadRequest:
            pass
        await target.answer()
    else:
        await target.answer(text, reply_markup=markup)

# Отправляет треки файлами, пачками по 10 (лимит Telegram)
async def send_tracks(call: CallbackQuery, tracks: list, shuffle: bool):
    file_ids = [t.file_id for t in tracks]
    if not file_ids:
        return await call.answer("Тут пока нет треков", show_alert=True)
    msg = call.message
    if not isinstance(msg, Message):
        return await call.answer("Сообщение недоступно", show_alert=True)
    if shuffle:
        random.shuffle(file_ids)
    await call.answer()
    # один трек отправляем отдельно: в альбоме Telegram должно быть минимум 2
    for i in range(0, len(file_ids), 10):
        chunk = file_ids[i:i + 10]
        if len(chunk) == 1:
            await msg.answer_audio(chunk[0])
        else:
            await msg.answer_media_group([InputMediaAudio(media=f) for f in chunk])


# ====================================================================
#  ЭКРАНЫ
# ====================================================================

# Экран: главное меню
async def show_menu(target):
    await render(target, "Пришли аудиофайл, и я его сохраню.\nИли выбери раздел библиотеки:", kb(
        [b("🎵 Все треки", "page:0:0")],
        [b("💿 Альбомы", "kinds:album"), b("📋 Плейлисты", "kinds:playlist")],
        [b("🎤 Исполнители", "artists:0")]
    ))

# Экран: список альбомов или плейлистов
async def show_kinds(target, kind: str):
    async with SessionLocal() as session:
        cols = await repo.list_collections(session, target.from_user.id, kind)  # [(коллекция, число треков)]
    title = "💿 Альбомы" if kind == "album" else "📋 Плейлисты"
    rows = [[b(f"{c.name} ({n})", f"col:{c.id}")] for c, n in cols]
    rows.append([b("➕ Создать", f"new:{kind}")])
    rows.append([b("⬅ Назад", "menu")])
    await render(target, title if cols else f"{title}\n\nПока пусто.", kb(*rows))

# Экран: один альбом или плейлист
async def show_collection(target, col_id: int):
    uid = target.from_user.id
    async with SessionLocal() as session:
        col = await repo.get_collection(session, col_id, uid)
        count = await repo.collection_size(session, col_id) if col else 0
        artists = await repo.collection_artists(session, col_id) if col and col.kind == "album" else []
    if not col:
        return await show_menu(target)
    icon = "💿" if col.kind == "album" else "📋"
    text = f"{icon} {col.name}\n"
    if col.kind == "album":
        names = ", ".join(a.name for a in artists[:20]) or "—"
        if len(artists) > 20:
            names += f" и ещё {len(artists) - 20}"
        text += f"Исполнители: {names}\n"
    text += f"Треков: {count}"
    rows = [
        [b("▶ Отправить", f"send:{col_id}"), b("🔀 Перемешать", f"shuf:{col_id}")],
        [b("➕ Добавить треки", f"add:{col_id}"), b("🎵 Треки", f"page:{col_id}:0")],
        [b("✏ Название", f"edit:{col_id}")],
        *artist_rows(artists, f"col:{col_id}"),
        [b("❌ Удалить", f"delc:{col_id}"), b("⬅ Назад", f"kinds:{col.kind}")],
    ]
    await render(target, text, kb(*rows))

# col_id: 0 = все треки, >0 = коллекция, <0 = исполнитель (минус его id)
# Достаёт нужный набор треков по числу col_id
async def load_tracks(session, col_id: int, uid: int):
    if col_id == 0:
        return await repo.list_tracks(session, uid)
    if col_id > 0:
        col = await repo.get_collection(session, col_id, uid)
        return await repo.collection_tracks(session, col_id) if col else []
    artist = await repo.get_artist(session, -col_id, uid)
    return await repo.artist_tracks(session, artist.id) if artist else []

# Экран: список треков по страницам (все / коллекция / исполнитель)
async def show_tracks(target, col_id: int, page: int = 0):
    uid = target.from_user.id
    albums = []
    async with SessionLocal() as session:
        if col_id == 0:
            title, back = "🎵 Все треки", "menu"
        elif col_id > 0:
            col = await repo.get_collection(session, col_id, uid)
            if not col:
                return await show_menu(target)
            title, back = col.name, f"col:{col_id}"
        else:
            artist = await repo.get_artist(session, -col_id, uid)
            if not artist:
                return await show_artists(target)
            albums = await repo.artist_albums(session, artist.id)
            title = f"🎤 {artist.name}"
            back = artist_back.get(uid, {}).get(artist.id, "artists:0")
        tracks = await load_tracks(session, col_id, uid)

    if col_id < 0:
        title += f"\nТреков: {len(tracks)}\nАльбомов: {len(albums)}"

    # считаем страницы и не даём выйти за первую и последнюю
    pages = max(1, -(-len(tracks) // PAGE_SIZE))  # округление вверх
    page = min(max(page, 0), pages - 1)
    # сверху альбомы исполнителя (только на первой странице), ниже треки
    rows = [[b(f"💿 {a.name}"[:40], f"col:{a.id}")] for a in albums] if page == 0 else []
    rows += [[b(track_label(t), f"trk:{t.id}:{col_id}")]
             for t in tracks[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]]

    # ряд листания: ◀ 1/3 ▶
    nav = []
    if page > 0:
        nav.append(b("◀", f"page:{col_id}:{page - 1}"))
    nav.append(b(f"{page + 1}/{pages}", "noop"))
    if page < pages - 1:
        nav.append(b("▶", f"page:{col_id}:{page + 1}"))
    rows.append(nav)
    if col_id <= 0:
        rows.append([b("▶ Отправить все", f"send:{col_id}"), b("🔀 Перемешать", f"shuf:{col_id}")])
    rows.append([b("⬅ Назад", back)])
    await render(target, title if tracks else f"{title}\n\nПока пусто.", kb(*rows))

# Экран: карточка трека
async def show_track(target, track_id: int, col_id: int):
    async with SessionLocal() as session:
        t = await repo.get_track(session, track_id, target.from_user.id)
        artists = await repo.track_artists(session, track_id) if t else []
    if not t:
        return await show_tracks(target, col_id)
    rows = [[b("▶ Получить", f"get:{track_id}")]]
    if t.lyrics:
        rows.append([b("📄 Показать текст", f"ly:{track_id}:{col_id}")])
        rows.append([b("✏ Изменить текст", f"lye:{track_id}:{col_id}"),
                     b("🗑 Удалить текст", f"lyd:{track_id}:{col_id}")])
    else:
        rows.append([b("📝 Добавить текст", f"lye:{track_id}:{col_id}")])
    rows += artist_rows(artists, f"trk:{track_id}:{col_id}", col_id)
    if col_id > 0:
        rows.append([b("➖ Убрать из коллекции", f"rm:{track_id}:{col_id}")])
    rows.append([b("🗑 Удалить из библиотеки", f"delt:{track_id}:{col_id}")])
    rows.append([b("⬅ Назад", f"page:{col_id}:0")])
    await render(target, track_label(t) + ("\n📝 Есть текст" if t.lyrics else ""), kb(*rows))

# Экран: список исполнителей по страницам
async def show_artists(target, page: int = 0):
    async with SessionLocal() as session:
        artists = await repo.list_artists(session, target.from_user.id)  # [(исполнитель, число треков)]
    pages = max(1, -(-len(artists) // PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    rows = [[b(f"{a.name[:40]} ({n})", f"ar:{a.id}:artists:{page}")]
            for a, n in artists[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]]
    nav = []
    if page > 0:
        nav.append(b("◀", f"artists:{page - 1}"))
    nav.append(b(f"{page + 1}/{pages}", "noop"))
    if page < pages - 1:
        nav.append(b("▶", f"artists:{page + 1}"))
    rows.append(nav)
    rows.append([b("⬅ Назад", "menu")])
    text = "🎤 Исполнители"
    if not artists:
        text += "\n\nПока пусто. Пришли трек, у которого указан исполнитель."
    await render(target, text, kb(*rows))

# Текст-подсказка во время добавления треков
def upload_text(name: str, count: int) -> str:
    return (f"Присылай треки в «{name}».\n"
            f"Сейчас в коллекции: {count}\n\n"
            f"Когда закончишь, нажми «Готово».")

# Начинает создание коллекции: включает ожидание названия
async def start_create(target, state: FSMContext, kind: str):
    await state.clear()
    await state.set_state(CreateFlow.name)
    await state.update_data(kind=kind)
    word = "альбома" if kind == "album" else "плейлиста"
    await render(target, f"Напиши название {word} (или /cancel для отмены):")


# ====================================================================
#  КОМАНДЫ И СООБЩЕНИЯ (порядок важен: срабатывает первый подходящий)
# ====================================================================

# /start, /menu, /list — сброс режима и главное меню
@dp.message(Command("start", "menu", "list"))
async def cmd_start(message: Message, state: FSMContext):
    assert message.from_user is not None
    await state.clear()
    async with SessionLocal() as session:
        await repo.upsert_user(session, message.from_user.id, message.from_user.username)
    await show_menu(message)

# /new_album
@dp.message(Command("new_album"))
async def cmd_new_album(message: Message, state: FSMContext):
    await start_create(message, state, "album")

# /new_playlist
@dp.message(Command("new_playlist"))
async def cmd_new_playlist(message: Message, state: FSMContext):
    await start_create(message, state, "playlist")

# /cancel — выйти из любого режима
@dp.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Отменено.")
    await show_menu(message)

# Аудио в режиме добавления: в библиотеку + в коллекцию, обновить счётчик
@dp.message(Uploading.tracks, F.audio)
async def handle_audio_to_collection(message: Message, state: FSMContext):
    assert message.from_user is not None
    assert message.audio is not None
    st = await state.get_data()
    async with SessionLocal() as session:
        col = await repo.get_collection(session, st["col_id"], message.from_user.id)
        if not col:
            await state.clear()
            return await message.answer("Коллекция не найдена.")
        track = await save_audio(session, message)
        await repo.add_to_collection(session, col, track)
        count = await repo.collection_size(session, col.id)
    # обновляем счётчик в старом сообщении, а не шлём новое на каждый трек
    try:
        await bot.edit_message_text(
            upload_text(col.name, count), chat_id=message.chat.id, message_id=st["status_id"],
            reply_markup=kb([b("✅ Готово", f"done:{col.id}")]),
        )
    except TelegramBadRequest:
        pass

# Аудио вне режимов: просто в библиотеку и поставить 👍
@dp.message(F.audio)
async def handle_audio(message: Message):
    async with SessionLocal() as session:
        await save_audio(session, message)
    try:
        await message.react([ReactionTypeEmoji(emoji="👍")])
    except Exception:  # реакции недоступны - тогда обычный ответ
        await message.answer("Трек сохранён!")

# Пришло название новой коллекции
@dp.message(CreateFlow.name, F.text)
async def create_name(message: Message, state: FSMContext):
    assert message.from_user is not None
    assert message.text is not None
    kind = (await state.get_data())["kind"]
    async with SessionLocal() as session:
        await repo.upsert_user(session, message.from_user.id, message.from_user.username)
        col = await repo.create_collection(session, message.from_user.id, kind, message.text.strip()[:64])
    status = await message.answer(upload_text(col.name, 0), reply_markup=kb([b("✅ Готово", f"done:{col.id}")]))
    await state.set_state(Uploading.tracks)
    await state.update_data(col_id=col.id, status_id=status.message_id)

# Пришёл текст песни или новое название
@dp.message(EditCol.value, F.text)
async def edit_value(message: Message, state: FSMContext):
    assert message.from_user is not None
    assert message.text is not None
    st = await state.get_data()
    await state.clear()
    raw = message.text.strip()
    uid = message.from_user.id

    if st["field"] == "lyrics":
        async with SessionLocal() as session:
            await repo.set_lyrics(session, st["track_id"], uid, raw)
        return await show_track(message, st["track_id"], st["col_id"])

    async with SessionLocal() as session:
        await repo.update_collection(session, st["col_id"], uid, raw[:64])
    await show_collection(message, st["col_id"])

# Всё, что не подошло выше
@dp.message()
async def fallback(message: Message):
    await message.answer("Пришли аудиофайл или используй /start")

# ====================================================================
#  НАЖАТИЯ НА КНОПКИ
# ====================================================================

# кнопка-счётчик страниц
@dp.callback_query(F.data == "noop")
async def cb_noop(call: CallbackQuery):
    await call.answer()

# кнопка возврата в меню
@dp.callback_query(F.data == "menu")
async def cb_menu(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_menu(call)

# открыть список альбомов / плейлистов
@dp.callback_query(F.data.startswith("kinds:"))
async def cb_kinds(call: CallbackQuery):
    assert call.data is not None
    await show_kinds(call, call.data.split(":")[1])

# кнопка "Создать"
@dp.callback_query(F.data.startswith("new:"))
async def cb_new(call: CallbackQuery, state: FSMContext):
    assert call.data is not None
    await start_create(call, state, call.data.split(":")[1])

# открыть коллекцию
@dp.callback_query(F.data.startswith("col:"))
async def cb_col(call: CallbackQuery):
    assert call.data is not None
    await show_collection(call, int(call.data.split(":")[1]))

# листать треки
@dp.callback_query(F.data.startswith("page:"))
async def cb_page(call: CallbackQuery):
    assert call.data is not None
    _, col_id, page = call.data.split(":")
    await show_tracks(call, int(col_id), int(page))

# открыть карточку трека
@dp.callback_query(F.data.startswith("trk:"))
async def cb_trk(call: CallbackQuery):
    assert call.data is not None
    _, track_id, col_id = call.data.split(":")
    await show_track(call, int(track_id), int(col_id))

# "Получить": прислать файл
@dp.callback_query(F.data.startswith("get:"))
async def cb_get(call: CallbackQuery):
    assert call.data is not None
    async with SessionLocal() as session:
        t = await repo.get_track(session, int(call.data.split(":")[1]), call.from_user.id)
    msg = call.message
    if t and isinstance(msg, Message):
        await msg.answer_audio(t.file_id)
    await call.answer()


# показать текст (длинный режется по 4096 символов — лимит Telegram)
@dp.callback_query(F.data.startswith("ly:"))
async def cb_lyrics_show(call: CallbackQuery):
    assert call.data is not None
    track_id = int(call.data.split(":")[1])
    async with SessionLocal() as session:
        t = await repo.get_track(session, track_id, call.from_user.id)
    msg = call.message
    if not t or not t.lyrics or not isinstance(msg, Message):
        return await call.answer("Текста нет", show_alert=True)
    await call.answer()
    text = f"📝 {track_label(t)}\n\n{t.lyrics}"
    for i in range(0, len(text), 4096):
        await msg.answer(text[i:i + 4096])

# ждать новый текст песни
@dp.callback_query(F.data.startswith("lye:"))
async def cb_lyrics_edit(call: CallbackQuery, state: FSMContext):
    assert call.data is not None
    _, track_id, col_id = call.data.split(":")
    await state.set_state(EditCol.value)  # тот же режим ввода текста
    await state.update_data(track_id=int(track_id), col_id=int(col_id), field="lyrics")
    await render(call, "Пришли текст песни одним сообщением (или /cancel для отмены).\n"
                       "Если текст уже был, он заменится:")

# удалить текст
@dp.callback_query(F.data.startswith("lyd:"))
async def cb_lyrics_del(call: CallbackQuery):
    assert call.data is not None
    _, track_id, col_id = call.data.split(":")
    async with SessionLocal() as session:
        await repo.set_lyrics(session, int(track_id), call.from_user.id, None)
    await show_track(call, int(track_id), int(col_id))

# "Отправить" и "Перемешать"
@dp.callback_query(F.data.startswith(("send:", "shuf:")))
async def cb_send(call: CallbackQuery):
    assert call.data is not None
    action, col_id = call.data.split(":")
    async with SessionLocal() as session:
        tracks = await load_tracks(session, int(col_id), call.from_user.id)
    await send_tracks(call, tracks, action == "shuf")

# "Добавить треки": включить режим добавления
@dp.callback_query(F.data.startswith("add:"))
async def cb_add(call: CallbackQuery, state: FSMContext):
    assert call.data is not None
    col_id = int(call.data.split(":")[1])
    async with SessionLocal() as session:
        col = await repo.get_collection(session, col_id, call.from_user.id)
        count = await repo.collection_size(session, col_id) if col else 0
    if not col:
        return await show_menu(call)
    msg = call.message
    if not isinstance(msg, Message):
        return await call.answer("Сообщение недоступно", show_alert=True)
    await state.set_state(Uploading.tracks)
    await state.update_data(col_id=col_id, status_id=msg.message_id)
    await render(call, upload_text(col.name, count), kb([b("✅ Готово", f"done:{col_id}")]))

# "Готово": выйти из режима добавления
@dp.callback_query(F.data.startswith("done:"))
async def cb_done(call: CallbackQuery, state: FSMContext):
    assert call.data is not None
    await state.clear()
    await show_collection(call, int(call.data.split(":")[1]))

# ждать новое название
@dp.callback_query(F.data.startswith("edit:"))
async def cb_edit(call: CallbackQuery, state: FSMContext):
    assert call.data is not None
    col_id = int(call.data.split(":")[1])
    await state.set_state(EditCol.value)
    await state.update_data(col_id=col_id, field="name")
    await render(call, "Напиши новое название (или /cancel для отмены):")

# убрать трек из коллекции
@dp.callback_query(F.data.startswith("rm:"))
async def cb_rm(call: CallbackQuery):
    assert call.data is not None
    _, track_id, col_id = call.data.split(":")
    async with SessionLocal() as session:
        await repo.remove_from_collection(session, int(col_id), int(track_id), call.from_user.id)
    await show_tracks(call, int(col_id))

# спросить подтверждение удаления трека
@dp.callback_query(F.data.startswith("delt:"))
async def cb_delt(call: CallbackQuery):
    assert call.data is not None
    _, track_id, col_id = call.data.split(":")
    await render(call, "Удалить трек из библиотеки? Он пропадёт и из всех альбомов и плейлистов.", kb(
        [b("🗑 Да, удалить", f"delt_ok:{track_id}:{col_id}")],
        [b("⬅ Отмена", f"trk:{track_id}:{col_id}")],
    ))

# удалить трек
@dp.callback_query(F.data.startswith("delt_ok:"))
async def cb_delt_ok(call: CallbackQuery):
    assert call.data is not None
    _, track_id, col_id = call.data.split(":")
    async with SessionLocal() as session:
        await repo.delete_track(session, int(track_id), call.from_user.id)  # сам чистит ссылки в коллекциях
    await show_tracks(call, int(col_id))

# спросить подтверждение удаления коллекции
@dp.callback_query(F.data.startswith("delc:"))
async def cb_delc(call: CallbackQuery):
    assert call.data is not None
    col_id = call.data.split(":")[1]
    await render(call, "Удалить коллекцию? Треки останутся в библиотеке.", kb(
        [b("❌ Да, удалить", f"delc_ok:{col_id}")],
        [b("⬅ Отмена", f"col:{col_id}")],
    ))

# удалить коллекцию
@dp.callback_query(F.data.startswith("delc_ok:"))
async def cb_delc_ok(call: CallbackQuery):
    assert call.data is not None
    col_id = int(call.data.split(":")[1])
    async with SessionLocal() as session:
        col = await repo.get_collection(session, col_id, call.from_user.id)
        kind = col.kind if col else "playlist"
        await repo.delete_collection(session, col_id, call.from_user.id)
    await show_kinds(call, kind)

# открыть / листать список исполнителей
@dp.callback_query(F.data.startswith("artists:"))
async def cb_artists(call: CallbackQuery):
    assert call.data is not None
    await show_artists(call, int(call.data.split(":")[1]))

# открыть вкладку исполнителя
@dp.callback_query(F.data.startswith("ar:"))
async def cb_artist(call: CallbackQuery):
    assert call.data is not None
    # maxsplit=2: в "откуда" есть свои двоеточия, их не режем
    _, artist_id, origin = call.data.split(":", 2)
    remember_back(call.from_user.id, int(artist_id), origin)
    await show_tracks(call, -int(artist_id))

# ====================================================================
#  ЗАПУСК
# ====================================================================

# Меню команд рядом с полем ввода в Telegram
async def set_commands():
    await bot.set_my_commands([
        BotCommand(command="start", description="Главное меню: треки, альбомы, плейлисты"),
        BotCommand(command="new_album", description="Создать альбом"),
        BotCommand(command="new_playlist", description="Создать плейлист"),
        BotCommand(command="cancel", description="Отменить текущее действие")
    ])

# Запуск: таблицы -> исполнители -> команды -> ждать сообщения (polling)
async def main():
    await init_db()
    async with SessionLocal() as session:
        await repo.sync_artists(session)
    await set_commands()
    await dp.start_polling(bot)

# точка входа: выполняется при запуске python main.py
if __name__ == "__main__":
    asyncio.run(main())