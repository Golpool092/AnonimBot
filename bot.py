import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta
from typing import Optional, Dict, Tuple, List

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton, FSInputFile, InputMedia
)
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder
import aiosqlite

# Конфигурация
BOT_TOKEN = "8713172186:AAFLfaVOyfmxoj0-3G2fa0moOjhqlaJGy08"
ADMIN_IDS = [8146852590, 8297362616]
ADMIN_CHAT_ID = -5103203329
DB_PATH = "anontalk.db"

# Логирование
logging.basicConfig(level=logging.INFO)

# Инициализация
bot = Bot(token=BOT_TOKEN)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)

# FSM состояния
class Registration(StatesGroup):
    age = State()
    gender = State()
    bio = State()

class ReportState(StatesGroup):
    waiting_for_reason = State()

# Вспомогательные функции БД
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        # Пользователи
        await db.execute('''
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER UNIQUE,
                username TEXT,
                age INTEGER,
                gender TEXT,
                bio TEXT,
                rating REAL DEFAULT 0,
                likes_count INTEGER DEFAULT 0,
                dislikes_count INTEGER DEFAULT 0,
                total_dialogs INTEGER DEFAULT 0,
                total_time INTEGER DEFAULT 0,
                is_banned INTEGER DEFAULT 0,
                is_admin INTEGER DEFAULT 0,
                registered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        # Интересы (комнаты)
        await db.execute('''
            CREATE TABLE IF NOT EXISTS interests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                interest TEXT,
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            )
        ''')
        # Текущая комната пользователя
        await db.execute('''
            CREATE TABLE IF NOT EXISTS current_room (
                user_id INTEGER PRIMARY KEY,
                room TEXT
            )
        ''')
        # Очередь поиска
        await db.execute('''
            CREATE TABLE IF NOT EXISTS queue (
                user_id INTEGER PRIMARY KEY,
                room TEXT,
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        # Пары (диалоги)
        await db.execute('''
            CREATE TABLE IF NOT EXISTS pairs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user1_id INTEGER,
                user2_id INTEGER,
                started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                ended_at TIMESTAMP,
                is_active INTEGER DEFAULT 1
            )
        ''')
        # Лайки/дизлайки
        await db.execute('''
            CREATE TABLE IF NOT EXISTS likes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                from_user INTEGER,
                to_user INTEGER,
                pair_id INTEGER,
                type TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(from_user, to_user, pair_id)
            )
        ''')
        # Жалобы
        await db.execute('''
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reporter_id INTEGER,
                offender_id INTEGER,
                pair_id INTEGER,
                reason TEXT,
                resolved INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        # Сообщения для жалоб
        await db.execute('''
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pair_id INTEGER,
                from_user INTEGER,
                text TEXT,
                file_id TEXT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        await db.commit()

async def user_exists(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute('SELECT 1 FROM users WHERE user_id = ?', (user_id,))
        return await cursor.fetchone() is not None

async def register_user(user_id: int, username: str, age: int, gender: str, bio: str = ""):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            'INSERT INTO users (user_id, username, age, gender, bio) VALUES (?, ?, ?, ?, ?)',
            (user_id, username, age, gender, bio)
        )
        await db.commit()

async def get_user(user_id: int) -> Optional[Dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute('SELECT * FROM users WHERE user_id = ?', (user_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None

async def set_interest(user_id: int, interest: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('INSERT OR REPLACE INTO current_room (user_id, room) VALUES (?, ?)', (user_id, interest))
        await db.commit()

async def get_current_room(user_id: int) -> Optional[str]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute('SELECT room FROM current_room WHERE user_id = ?', (user_id,))
        row = await cursor.fetchone()
        return row[0] if row else 'general'  # по умолчанию общий чат

async def add_to_queue(user_id: int, room: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('INSERT OR REPLACE INTO queue (user_id, room) VALUES (?, ?)', (user_id, room))
        await db.commit()

async def remove_from_queue(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('DELETE FROM queue WHERE user_id = ?', (user_id,))
        await db.commit()

async def find_partner(user_id: int, room: str) -> Optional[int]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            'SELECT user_id FROM queue WHERE room = ? AND user_id != ? ORDER BY joined_at ASC LIMIT 1',
            (room, user_id)
        )
        row = await cursor.fetchone()
        return row[0] if row else None

async def create_pair(user1: int, user2: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            'INSERT INTO pairs (user1_id, user2_id) VALUES (?, ?) RETURNING id',
            (user1, user2)
        )
        row = await cursor.fetchone()
        await db.commit()
        return row[0]

async def get_active_pair(user_id: int) -> Optional[Tuple[int, int]]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            'SELECT id, user1_id, user2_id FROM pairs WHERE is_active = 1 AND (user1_id = ? OR user2_id = ?)',
            (user_id, user_id)
        )
        row = await cursor.fetchone()
        if row:
            pair_id, u1, u2 = row
            partner = u2 if u1 == user_id else u1
            return pair_id, partner
        return None

async def end_pair(pair_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            'UPDATE pairs SET is_active = 0, ended_at = CURRENT_TIMESTAMP WHERE id = ?',
            (pair_id,)
        )
        await db.commit()

async def add_like(from_user: int, to_user: int, pair_id: int, type_: str) -> bool:
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                'INSERT INTO likes (from_user, to_user, pair_id, type) VALUES (?, ?, ?, ?)',
                (from_user, to_user, pair_id, type_)
            )
            # Обновляем счетчики пользователя
            if type_ == 'like':
                await db.execute('UPDATE users SET likes_count = likes_count + 1 WHERE user_id = ?', (to_user,))
            else:
                await db.execute('UPDATE users SET dislikes_count = dislikes_count + 1 WHERE user_id = ?', (to_user,))
            # Пересчитываем рейтинг (просто среднее, можно формулу)
            await db.execute('''
                UPDATE users SET rating = (likes_count - dislikes_count) * 1.0 / (likes_count + dislikes_count + 1)
                WHERE user_id = ?
            ''', (to_user,))
            await db.commit()
            return True
    except aiosqlite.IntegrityError:
        return False

async def save_message(pair_id: int, from_user: int, text: str = None, file_id: str = None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            'INSERT INTO messages (pair_id, from_user, text, file_id) VALUES (?, ?, ?, ?)',
            (pair_id, from_user, text, file_id)
        )
        await db.commit()

async def get_last_messages(pair_id: int, limit: int = 10) -> List[Dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            'SELECT * FROM messages WHERE pair_id = ? ORDER BY timestamp DESC LIMIT ?',
            (pair_id, limit)
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows][::-1]  # возвращаем в хронологическом порядке

async def ban_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('UPDATE users SET is_banned = 1 WHERE user_id = ?', (user_id,))
        await db.commit()

async def unban_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('UPDATE users SET is_banned = 0 WHERE user_id = ?', (user_id,))
        await db.commit()

async def is_banned(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute('SELECT is_banned FROM users WHERE user_id = ?', (user_id,))
        row = await cursor.fetchone()
        return row and row[0] == 1

async def get_stats():
    async with aiosqlite.connect(DB_PATH) as db:
        # Всего пользователей
        cursor = await db.execute('SELECT COUNT(*) FROM users')
        total_users = (await cursor.fetchone())[0]
        # Онлайн (в диалогах)
        cursor = await db.execute('SELECT COUNT(DISTINCT user1_id) + COUNT(DISTINCT user2_id) FROM pairs WHERE is_active = 1')
        online = (await cursor.fetchone())[0] or 0
        # Диалогов сегодня
        today = datetime.now().date()
        cursor = await db.execute(
            'SELECT COUNT(*) FROM pairs WHERE DATE(started_at) = ?',
            (today.isoformat(),)
        )
        dialogs_today = (await cursor.fetchone())[0]
        return total_users, online, dialogs_today

async def get_user_stats(user_id: int) -> Dict:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        # Основные данные
        user = await get_user(user_id)
        # Количество лайков получено
        cursor = await db.execute('SELECT COUNT(*) FROM likes WHERE to_user = ? AND type = "like"', (user_id,))
        likes_received = (await cursor.fetchone())[0]
        cursor = await db.execute('SELECT COUNT(*) FROM likes WHERE to_user = ? AND type = "dislike"', (user_id,))
        dislikes_received = (await cursor.fetchone())[0]
        # Количество диалогов
        cursor = await db.execute('SELECT COUNT(*) FROM pairs WHERE user1_id = ? OR user2_id = ?', (user_id, user_id))
        total_dialogs = (await cursor.fetchone())[0]
        # Время в диалогах (сумма)
        cursor = await db.execute('''
            SELECT SUM(CAST((julianday(ended_at) - julianday(started_at)) * 24 * 60 AS INTEGER))
            FROM pairs WHERE (user1_id = ? OR user2_id = ?) AND ended_at IS NOT NULL
        ''', (user_id, user_id))
        total_time = (await cursor.fetchone())[0] or 0
        return {
            'age': user['age'],
            'gender': user['gender'],
            'bio': user['bio'],
            'rating': user['rating'],
            'likes_received': likes_received,
            'dislikes_received': dislikes_received,
            'total_dialogs': total_dialogs,
            'total_time': total_time
        }

# Клавиатуры
def main_menu_keyboard():
    kb = ReplyKeyboardBuilder()
    kb.add(KeyboardButton(text="🔍 Поиск"))
    kb.add(KeyboardButton(text="🚪 Комнаты"))
    kb.add(KeyboardButton(text="👤 Профиль"))
    kb.add(KeyboardButton(text="📊 Моя статистика"))
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True)

def rooms_keyboard():
    kb = ReplyKeyboardBuilder()
    rooms = ["Общий чат", "Игры", "Музыка", "Спорт", "IT"]
    for room in rooms:
        kb.add(KeyboardButton(text=room))
    kb.add(KeyboardButton(text="🔙 Назад"))
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True)

def chat_keyboard():
    kb = ReplyKeyboardBuilder()
    kb.add(KeyboardButton(text="👍 Лайк"))
    kb.add(KeyboardButton(text="👎 Дизлайк"))
    kb.add(KeyboardButton(text="🚩 Пожаловаться"))
    kb.add(KeyboardButton(text="❌ Завершить"))
    kb.adjust(2)
    return kb.as_markup(resize_keyboard=True)

def report_inline_keyboard(offender_id: int, pair_id: int):
    builder = InlineKeyboardBuilder()
    builder.button(text="Заблокировать", callback_data=f"ban:{offender_id}:{pair_id}")
    builder.button(text="Игнор", callback_data=f"ignore:{pair_id}")
    builder.adjust(2)
    return builder.as_markup()

# Хэндлеры
@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    user_id = message.from_user.id
    if await is_banned(user_id):
        await message.answer("Вы забанены.")
        return
    if await user_exists(user_id):
        await message.answer("Добро пожаловать обратно!", reply_markup=main_menu_keyboard())
    else:
        await state.set_state(Registration.age)
        await message.answer("Привет! Для регистрации укажите ваш возраст (должен быть больше 13):")

@dp.message(Registration.age)
async def reg_age(message: Message, state: FSMContext):
    try:
        age = int(message.text)
        if age < 13:
            await message.answer("Возраст должен быть больше 13. Попробуйте снова.")
            return
    except ValueError:
        await message.answer("Пожалуйста, введите число.")
        return
    await state.update_data(age=age)
    await state.set_state(Registration.gender)
    await message.answer("Укажите ваш пол (М/Ж/Другое):")

@dp.message(Registration.gender)
async def reg_gender(message: Message, state: FSMContext):
    gender = message.text.strip().lower()
    if gender not in ['м', 'ж', 'другое']:
        await message.answer("Пожалуйста, выберите М, Ж или Другое.")
        return
    await state.update_data(gender=gender)
    await state.set_state(Registration.bio)
    await message.answer("Расскажите немного о себе (можно пропустить, отправив '-'):")

@dp.message(Registration.bio)
async def reg_bio(message: Message, state: FSMContext):
    bio = message.text if message.text != '-' else ""
    data = await state.get_data()
    await register_user(
        user_id=message.from_user.id,
        username=message.from_user.username or "Аноним",
        age=data['age'],
        gender=data['gender'],
        bio=bio
    )
    await state.clear()
    await message.answer("Регистрация завершена!", reply_markup=main_menu_keyboard())

@dp.message(F.text == "👤 Профиль")
@dp.message(Command("profile"))
async def cmd_profile(message: Message):
    user_id = message.from_user.id
    user = await get_user(user_id)
    if not user:
        await message.answer("Сначала зарегистрируйтесь через /start")
        return
    text = (f"👤 Профиль\n"
            f"Возраст: {user['age']}\n"
            f"Пол: {user['gender']}\n"
            f"О себе: {user['bio'] or 'не указано'}\n"
            f"Рейтинг: {user['rating']:.2f}\n"
            f"Диалогов: {user['total_dialogs']}")
    await message.answer(text)

@dp.message(F.text == "🚪 Комнаты")
@dp.message(Command("rooms"))
async def cmd_rooms(message: Message):
    await message.answer("Выберите комнату для поиска:", reply_markup=rooms_keyboard())

@dp.message(F.text.in_(["Общий чат", "Игры", "Музыка", "Спорт", "IT"]))
async def room_selected(message: Message):
    room_map = {
        "Общий чат": "general",
        "Игры": "games",
        "Музыка": "music",
        "Спорт": "sport",
        "IT": "it"
    }
    room = room_map[message.text]
    await set_interest(message.from_user.id, room)
    await message.answer(f"Установлена комната: {message.text}", reply_markup=main_menu_keyboard())

@dp.message(F.text == "🔙 Назад")
async def back_to_main(message: Message):
    await message.answer("Главное меню", reply_markup=main_menu_keyboard())

@dp.message(F.text == "🔍 Поиск")
@dp.message(Command("search"))
async def cmd_search(message: Message):
    user_id = message.from_user.id
    if await is_banned(user_id):
        await message.answer("Вы забанены.")
        return
    # Проверим, не в диалоге ли уже
    if await get_active_pair(user_id):
        await message.answer("Вы уже в диалоге. Используйте /stop для завершения.")
        return
    room = await get_current_room(user_id)
    await add_to_queue(user_id, room)
    await message.answer(f"Ищем собеседника в комнате '{room}'...", reply_markup=main_menu_keyboard())
    # Запускаем задачу поиска партнера
    asyncio.create_task(search_partner(user_id, room))

async def search_partner(user_id: int, room: str):
    await asyncio.sleep(1)  # небольшая задержка
    partner_id = await find_partner(user_id, room)
    if partner_id:
        # Убираем обоих из очереди
        await remove_from_queue(user_id)
        await remove_from_queue(partner_id)
        # Создаем пару
        pair_id = await create_pair(user_id, partner_id)
        # Уведомляем обоих
        await bot.send_message(user_id, "Собеседник найден! Чат анонимен.", reply_markup=chat_keyboard())
        await bot.send_message(partner_id, "Собеседник найден! Чат анонимен.", reply_markup=chat_keyboard())

@dp.message(F.text == "❌ Завершить")
@dp.message(Command("stop"))
async def cmd_stop(message: Message):
    user_id = message.from_user.id
    pair = await get_active_pair(user_id)
    if not pair:
        await message.answer("Вы не в диалоге.")
        return
    pair_id, partner_id = pair
    await end_pair(pair_id)
    await bot.send_message(user_id, "Диалог завершен.", reply_markup=main_menu_keyboard())
    await bot.send_message(partner_id, "Собеседник завершил диалог.", reply_markup=main_menu_keyboard())
    # Предложение оценить
    await bot.send_message(user_id, "Оцените собеседника?", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👍 Лайк", callback_data=f"rate_like:{partner_id}:{pair_id}"),
         InlineKeyboardButton(text="👎 Дизлайк", callback_data=f"rate_dislike:{partner_id}:{pair_id}")]
    ]))
    await bot.send_message(partner_id, "Оцените собеседника?", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👍 Лайк", callback_data=f"rate_like:{user_id}:{pair_id}"),
         InlineKeyboardButton(text="👎 Дизлайк", callback_data=f"rate_dislike:{user_id}:{pair_id}")]
    ]))

@dp.message(F.text == "👍 Лайк")
async def like_button(message: Message):
    user_id = message.from_user.id
    pair = await get_active_pair(user_id)
    if not pair:
        await message.answer("Вы не в диалоге.")
        return
    pair_id, partner_id = pair
    success = await add_like(user_id, partner_id, pair_id, 'like')
    if success:
        await message.answer("Вы поставили лайк собеседнику!")
    else:
        await message.answer("Вы уже оценивали этого собеседника в данном диалоге.")

@dp.message(F.text == "👎 Дизлайк")
async def dislike_button(message: Message):
    user_id = message.from_user.id
    pair = await get_active_pair(user_id)
    if not pair:
        await message.answer("Вы не в диалоге.")
        return
    pair_id, partner_id = pair
    success = await add_like(user_id, partner_id, pair_id, 'dislike')
    if success:
        await message.answer("Вы поставили дизлайк собеседнику!")
    else:
        await message.answer("Вы уже оценивали этого собеседника в данном диалоге.")

@dp.message(F.text == "🚩 Пожаловаться")
async def report_button(message: Message, state: FSMContext):
    user_id = message.from_user.id
    pair = await get_active_pair(user_id)
    if not pair:
        await message.answer("Вы не в диалоге.")
        return
    pair_id, partner_id = pair
    await state.update_data(pair_id=pair_id, offender_id=partner_id)
    await state.set_state(ReportState.waiting_for_reason)
    await message.answer("Опишите причину жалобы (или отправьте '-' для пропуска):")

@dp.message(ReportState.waiting_for_reason)
async def report_reason(message: Message, state: FSMContext):
    reason = message.text if message.text != '-' else ""
    data = await state.get_data()
    pair_id = data['pair_id']
    offender_id = data['offender_id']
    reporter_id = message.from_user.id
    # Сохраняем жалобу
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            'INSERT INTO reports (reporter_id, offender_id, pair_id, reason) VALUES (?, ?, ?, ?)',
            (reporter_id, offender_id, pair_id, reason)
        )
        await db.commit()
    # Получаем последние сообщения
    last_msgs = await get_last_messages(pair_id, 10)
    # Отправляем админам
    admin_text = f"🚩 Жалоба от {reporter_id} на {offender_id}\nПричина: {reason or 'не указана'}\n\nПоследние сообщения:"
    await bot.send_message(ADMIN_CHAT_ID, admin_text)
    for msg in last_msgs:
        if msg['text']:
            await bot.send_message(ADMIN_CHAT_ID, f"От {msg['from_user']}: {msg['text']}")
        elif msg['file_id']:
            # Пытаемся отправить как фото/документ (упрощенно)
            await bot.send_message(ADMIN_CHAT_ID, f"От {msg['from_user']}: [медиа] (file_id: {msg['file_id']})")
    # Кнопки для блокировки
    await bot.send_message(
        ADMIN_CHAT_ID,
        "Действия:",
        reply_markup=report_inline_keyboard(offender_id, pair_id)
    )
    await state.clear()
    await message.answer("Жалоба отправлена администраторам.", reply_markup=chat_keyboard())

@dp.callback_query(lambda c: c.data.startswith('ban:'))
async def ban_callback(callback: CallbackQuery):
    _, offender_id, pair_id = callback.data.split(':')
    offender_id = int(offender_id)
    await ban_user(offender_id)
    await callback.message.answer(f"Пользователь {offender_id} забанен.")
    await callback.answer()
    # Можно также завершить диалог, если активен
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('UPDATE pairs SET is_active = 0 WHERE id = ?', (pair_id,))
        await db.commit()
    await bot.send_message(offender_id, "Вы были забанены администратором.")

@dp.callback_query(lambda c: c.data.startswith('ignore:'))
async def ignore_callback(callback: CallbackQuery):
    _, pair_id = callback.data.split(':')
    await callback.message.answer("Жалоба проигнорирована.")
    await callback.answer()

@dp.callback_query(lambda c: c.data.startswith('rate_'))
async def rate_callback(callback: CallbackQuery):
    data = callback.data.split(':')
    action = data[0]  # rate_like или rate_dislike
    partner_id = int(data[1])
    pair_id = int(data[2])
    user_id = callback.from_user.id
    if action == 'rate_like':
        await add_like(user_id, partner_id, pair_id, 'like')
        await callback.answer("Лайк учтен!")
    else:
        await add_like(user_id, partner_id, pair_id, 'dislike')
        await callback.answer("Дизлайк учтен!")
    await callback.message.delete_reply_markup()

@dp.message(F.text == "📊 Моя статистика")
@dp.message(Command("mystats"))
async def cmd_mystats(message: Message):
    user_id = message.from_user.id
    stats = await get_user_stats(user_id)
    text = (f"📊 Ваша статистика:\n"
            f"Возраст: {stats['age']}\n"
            f"Пол: {stats['gender']}\n"
            f"О себе: {stats['bio'] or 'не указано'}\n"
            f"Рейтинг: {stats['rating']:.2f}\n"
            f"Получено лайков: {stats['likes_received']}\n"
            f"Получено дизлайков: {stats['dislikes_received']}\n"
            f"Всего диалогов: {stats['total_dialogs']}\n"
            f"Время в чатах: {stats['total_time']} мин.")
    await message.answer(text)

# Админские команды
@dp.message(Command("ban"))
async def cmd_ban(message: Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    args = message.text.split()
    if len(args) != 2:
        await message.answer("Использование: /ban user_id")
        return
    try:
        user_id = int(args[1])
    except ValueError:
        await message.answer("ID должен быть числом")
        return
    await ban_user(user_id)
    await message.answer(f"Пользователь {user_id} забанен.")

@dp.message(Command("unban"))
async def cmd_unban(message: Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    args = message.text.split()
    if len(args) != 2:
        await message.answer("Использование: /unban user_id")
        return
    try:
        user_id = int(args[1])
    except ValueError:
        await message.answer("ID должен быть числом")
        return
    await unban_user(user_id)
    await message.answer(f"Пользователь {user_id} разбанен.")

@dp.message(Command("stats"))
async def cmd_stats(message: Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    total, online, today = await get_stats()
    await message.answer(f"📊 Статистика:\nВсего пользователей: {total}\nСейчас онлайн: {online}\nДиалогов сегодня: {today}")

@dp.message(Command("broadcast"))
async def cmd_broadcast(message: Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    text = message.text.replace('/broadcast', '', 1).strip()
    if not text:
        await message.answer("Введите текст рассылки.")
        return
    # Получаем всех пользователей
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute('SELECT user_id FROM users WHERE is_banned = 0')
        rows = await cursor.fetchall()
    sent = 0
    for (user_id,) in rows:
        try:
            await bot.send_message(user_id, f"📢 Рассылка:\n{text}")
            sent += 1
            await asyncio.sleep(0.05)  # чтобы избежать флуда
        except Exception:
            pass
    await message.answer(f"Рассылка отправлена {sent} пользователям.")

# Пересылка сообщений между собеседниками
@dp.message(F.text)
async def handle_text(message: Message):
    user_id = message.from_user.id
    pair = await get_active_pair(user_id)
    if not pair:
        await message.answer("Вы не в диалоге. Начните поиск через /search", reply_markup=main_menu_keyboard())
        return
    pair_id, partner_id = pair
    # Сохраняем сообщение
    await save_message(pair_id, user_id, text=message.text)
    # Отправляем партнеру
    await bot.send_message(partner_id, f"👤 Собеседник: {message.text}")

@dp.message(F.photo)
async def handle_photo(message: Message):
    user_id = message.from_user.id
    pair = await get_active_pair(user_id)
    if not pair:
        return
    pair_id, partner_id = pair
    file_id = message.photo[-1].file_id
    await save_message(pair_id, user_id, file_id=file_id)
    await bot.send_photo(partner_id, file_id, caption="📸 Фото от собеседника")

@dp.message(F.video)
async def handle_video(message: Message):
    user_id = message.from_user.id
    pair = await get_active_pair(user_id)
    if not pair:
        return
    pair_id, partner_id = pair
    file_id = message.video.file_id
    await save_message(pair_id, user_id, file_id=file_id)
    await bot.send_video(partner_id, file_id, caption="🎥 Видео от собеседника")

# Аналогично для других типов медиа (документы, голосовые и т.д.) можно добавить по необходимости

async def main():
    await init_db()
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())