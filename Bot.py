import asyncio
import logging
import os
import time
from typing import List, Dict, Tuple

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, KeyboardButton, Message, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.dispatcher.middlewares.base import BaseMiddleware
from typing import Callable, Awaitable, Dict, Any


# ================== НАСТРОЙКИ ==================
def _load_env_file(path: str = ".env") -> None:
    """
    Простейшая загрузка .env без зависимости python-dotenv.
    Поддерживает строки формата KEY=VALUE (без кавычек).
    """
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
    except Exception:
        # Если .env не читается — просто игнорируем
        return

_load_env_file(".env")

BOT_TOKEN = os.getenv("BOT_TOKEN")  # бери из .env
ADMIN_ID = 352103221  # твой Telegram ID

# Антиспам: как часто один и тот же пользователь может отправлять заявку (в секундах)
COOLDOWN_SECONDS = 5 * 60  # 5 минут

if not BOT_TOKEN:
    raise RuntimeError("❌ Не задан BOT_TOKEN. Создай .env рядом с Bot.py и добавь строку BOT_TOKEN=...")

# ================== ЛОГИ ==================
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("leads_bot")

KNOWN_REPLY_BUTTONS = {
    "🚀 Продолжить",
    "🏢 Бизнес / компания",
    "🚀 Стартап / продукт",
    "👤 Частный проект",
    "❓ Пока не понимаю",
    "🛒 Продажи / каталог",
    "📩 Приём заявок",
    "🔄 Автоматизация процессов",
    "💬 Поддержка клиентов",
    "❓ Сложно сказать",
    "🤖 Да, есть примеры",
    "👀 Видел похожие",
    "❌ Нет",
    "⏳ Без спешки",
    "📅 В течение месяца",
    "⚡ Срочно",
    "❓ Пока не знаю",
    "✍️ Добавить комментарий",
    "⏭ Пропустить",
    "Telegram",
    "✅ Отправить",
    "🔄 Изменить",
    "🔄 Начать заново",
}


# ================== MIDDLEWARE ==================
class ReplyButtonLoggerMiddleware(BaseMiddleware):
    def __init__(self, known_buttons: set[str]):
        self.known_buttons = known_buttons

    async def __call__(
        self,
        handler: Callable[[Message, Dict[str, Any]], Awaitable[Any]],
        event: Message,
        data: Dict[str, Any],
    ) -> Any:
        # Логируем только сообщения, которые пришли через ReplyKeyboard кнопки
        if isinstance(event, Message) and event.text and event.text in self.known_buttons:
            state: Optional[FSMContext] = data.get("state")
            st = await state.get_state() if state else None
            logger.info(f"REPLY_BTN | {user_tag(event)} | state={st} | text='{event.text}'")
        return await handler(event, data)


class AntiSpamMiddleware(BaseMiddleware):
    """Простой анти-спам: отсекает слишком частые сообщения/клики от одного пользователя."""

    def __init__(self, min_interval_sec: float = 0.35):
        self.min_interval_sec = float(min_interval_sec)
        self._last_ts: Dict[int, float] = {}

    def _allowed(self, user_id: int) -> bool:
        now = time.time()
        last = self._last_ts.get(user_id, 0.0)
        if now - last < self.min_interval_sec:
            return False
        self._last_ts[user_id] = now
        return True

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if not user:
            return await handler(event, data)

        # Не троттлим /start и другие команды
        if isinstance(event, Message) and event.text and event.text.startswith("/"):
            return await handler(event, data)

        if not self._allowed(user.id):
            # Для callback — обязательно ответить, чтобы Telegram не крутил "часики"
            if isinstance(event, CallbackQuery):
                try:
                    await event.answer("⏳ Слишком быстро", show_alert=False)
                except Exception:
                    pass
            return  # просто игнорируем слишком частые нажатия/сообщения

        return await handler(event, data)

def user_tag(obj) -> str:
    u = obj.from_user
    uname = f"@{u.username}" if u.username else "no_username"
    return f"user={u.id} ({uname})"

def fmt_seconds_to_mmss(seconds: int) -> str:
    if seconds < 0:
        seconds = 0
    m = seconds // 60
    s = seconds % 60
    return f"{s} сек." if m <= 0 else f"{m} мин. {s} сек."

# ================== АНТИСПАМ (в памяти) ==================
_last_submit_ts: Dict[int, float] = {}  # user_id -> unix timestamp

def can_submit(user_id: int) -> Tuple[bool, int]:
    """
    Возвращает (можно ли отправлять, сколько секунд осталось ждать)
    """
    now = time.time()
    last = _last_submit_ts.get(user_id)
    if last is None:
        return True, 0
    elapsed = now - last
    remain = int(COOLDOWN_SECONDS - elapsed)
    if remain <= 0:
        return True, 0
    return False, remain

def mark_submitted(user_id: int) -> None:
    _last_submit_ts[user_id] = time.time()

# ================== FSM ==================
class LeadForm(StatesGroup):
    context = State()
    goal = State()
    features = State()
    examples = State()
    timeline = State()
    comment = State()
    contact = State()
    confirm = State()

# ================== BOT ==================
bot = Bot(BOT_TOKEN)
dp = Dispatcher()
dp.message.middleware(AntiSpamMiddleware())
dp.callback_query.middleware(AntiSpamMiddleware())
dp.message.middleware(ReplyButtonLoggerMiddleware(KNOWN_REPLY_BUTTONS))


# ================== /start ==================
@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    logger.info(f"/start | {user_tag(message)}")

    text = (
        "Здравствуйте 👋\n\n"
        "Я занимаюсь разработкой Telegram-ботов под задачи бизнеса и сервисов.\n\n"
        "Чтобы предложить оптимальное решение,\n"
        "мне нужно задать несколько вопросов."
    )

    keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="🚀 Продолжить")]],
        resize_keyboard=True
    )

    await message.answer(text, reply_markup=keyboard)


# ================== КОНТЕКСТ ==================
@dp.message(F.text == "🚀 Продолжить")
async def ask_context(message: Message, state: FSMContext):
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🏢 Бизнес / компания")],
            [KeyboardButton(text="🚀 Стартап / продукт")],
            [KeyboardButton(text="👤 Частный проект")],
            [KeyboardButton(text="❓ Пока не понимаю")],
        ],
        resize_keyboard=True
    )
    await message.answer("В каком формате планируется проект?", reply_markup=keyboard)
    await state.set_state(LeadForm.context)
    logger.info(f"FSM → context | {user_tag(message)}")

@dp.message(LeadForm.context)
async def save_context(message: Message, state: FSMContext):
    await state.update_data(context=message.text)
    logger.info(f"SAVE context='{message.text}' | {user_tag(message)}")
    await ask_goal(message, state)

# ================== ЦЕЛЬ ==================
async def ask_goal(message: Message, state: FSMContext):
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🛒 Продажи / каталог")],
            [KeyboardButton(text="📩 Приём заявок")],
            [KeyboardButton(text="🔄 Автоматизация процессов")],
            [KeyboardButton(text="💬 Поддержка клиентов")],
            [KeyboardButton(text="❓ Сложно сказать")],
        ],
        resize_keyboard=True
    )
    await message.answer("Какую основную задачу должен решать бот?", reply_markup=keyboard)
    await state.set_state(LeadForm.goal)
    logger.info(f"FSM → goal | {user_tag(message)}")

@dp.message(LeadForm.goal)
async def save_goal(message: Message, state: FSMContext):
    await state.update_data(goal=message.text)
    logger.info(f"SAVE goal='{message.text}' | {user_tag(message)}")
    await ask_features(message, state)

# ================== ФУНКЦИИ (INLINE) ==================
FEATURES = [
    "📦 Каталог товаров / услуг",
    "🧾 Оформление заказов",
    "🔔 Уведомления",
    "📊 Интеграции (таблицы, CRM)",
    "🤖 Другое",
]

async def ask_features(message: Message, state: FSMContext):
    builder = InlineKeyboardBuilder()
    for f in FEATURES:
        builder.button(text=f, callback_data=f"feat::{f}")
    builder.button(text="✅ Готово", callback_data="feat::done")
    builder.adjust(1)

    await state.update_data(features=[])
    await message.answer(
        "Что примерно должно быть в боте?\nМожно выбрать несколько вариантов.",
        reply_markup=builder.as_markup()
    )
    await state.set_state(LeadForm.features)
    logger.info(f"FSM → features | {user_tag(message)}")

@dp.callback_query(LeadForm.features, F.data.startswith("feat::"))
async def collect_features(call: CallbackQuery, state: FSMContext):
    payload = call.data.replace("feat::", "", 1)
    logger.info(f"INLINE '{payload}' | {user_tag(call)}")

    data = await state.get_data()
    features: List[str] = data.get("features", [])

    if payload == "done":
        await call.message.delete()
        await ask_examples(call.message, state)
        await call.answer()
        return

    if payload not in features:
        features.append(payload)
        await state.update_data(features=features)
        await call.answer("Добавлено")
    else:
        await call.answer("Уже выбрано")

# ================== ПРИМЕРЫ ==================
async def ask_examples(message: Message, state: FSMContext):
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🤖 Да, есть примеры")],
            [KeyboardButton(text="👀 Видел похожие")],
            [KeyboardButton(text="❌ Нет")],
        ],
        resize_keyboard=True
    )
    await message.answer("Есть ли примеры ботов, на которые вы ориентируетесь?", reply_markup=keyboard)
    await state.set_state(LeadForm.examples)
    logger.info(f"FSM → examples | {user_tag(message)}")

@dp.message(LeadForm.examples)
async def save_examples(message: Message, state: FSMContext):
    await state.update_data(examples=message.text)
    logger.info(f"SAVE examples='{message.text}' | {user_tag(message)}")
    await ask_timeline(message, state)

# ================== СРОКИ ==================
async def ask_timeline(message: Message, state: FSMContext):
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="⏳ Без спешки")],
            [KeyboardButton(text="📅 В течение месяца")],
            [KeyboardButton(text="⚡ Срочно")],
            [KeyboardButton(text="❓ Пока не знаю")],
        ],
        resize_keyboard=True
    )
    await message.answer("Ориентировочные сроки проекта?", reply_markup=keyboard)
    await state.set_state(LeadForm.timeline)
    logger.info(f"FSM → timeline | {user_tag(message)}")

@dp.message(LeadForm.timeline)
async def save_timeline(message: Message, state: FSMContext):
    await state.update_data(timeline=message.text)
    logger.info(f"SAVE timeline='{message.text}' | {user_tag(message)}")
    await ask_comment(message, state)

# ================== КОММЕНТАРИЙ ==================
async def ask_comment(message: Message, state: FSMContext):
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✍️ Добавить комментарий")],
            [KeyboardButton(text="⏭ Пропустить")],
        ],
        resize_keyboard=True
    )
    await message.answer("Если есть важные детали — можете написать.\nИли пропустить шаг.", reply_markup=keyboard)
    await state.set_state(LeadForm.comment)
    logger.info(f"FSM → comment | {user_tag(message)}")

@dp.message(LeadForm.comment)
async def save_comment(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        await state.update_data(comment="—")
        logger.info(f"SAVE comment='—' | {user_tag(message)}")
        await ask_contact(message, state)
        return

    if message.text == "✍️ Добавить комментарий":
        await message.answer("Ок, напишите детали одним сообщением 🙂")
        return

    await state.update_data(comment=message.text)
    logger.info(f"SAVE comment='{message.text}' | {user_tag(message)}")
    await ask_contact(message, state)

# ================== КОНТАКТ ==================
async def ask_contact(message: Message, state: FSMContext):
    keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="Telegram")]],
        resize_keyboard=True
    )
    await message.answer("Как удобнее с вами связаться?", reply_markup=keyboard)
    await state.set_state(LeadForm.contact)
    logger.info(f"FSM → contact | {user_tag(message)}")

@dp.message(LeadForm.contact)
async def save_contact(message: Message, state: FSMContext):
    contact = f"@{message.from_user.username}" if message.from_user.username else "Telegram"
    await state.update_data(contact=contact)
    logger.info(f"SAVE contact='{contact}' | {user_tag(message)}")
    await show_confirm(message, state)

# ================== АВТООТВЕТ ==================
def build_auto_reply(goal: str, features: List[str]) -> str:
    if "Продажи" in goal:
        return (
            "Судя по ответам, вам подойдёт бот-каталог:\n"
            "• показ товаров или услуг\n"
            "• оформление заказов\n"
            "• уведомления менеджеру\n\n"
            "Такой бот часто упрощает продажи и обработку клиентов."
        )
    if "Приём заявок" in goal:
        return (
            "По описанию подходит бот для приёма заявок:\n"
            "• форма с вопросами\n"
            "• автоматическая обработка\n"
            "• уведомления\n\n"
            "Это удобно для услуг и консультаций."
        )
    if "Автоматизация" in goal:
        return (
            "Вижу задачу автоматизации:\n"
            "• сбор данных\n"
            "• интеграции (таблицы/CRM)\n"
            "• уведомления\n\n"
            "Обычно такие боты экономят время и снижают ручную работу."
        )
    if "Поддержка" in goal:
        return (
            "Похоже, вам нужен бот для поддержки клиентов:\n"
            "• ответы на частые вопросы\n"
            "• маршрутизация обращений\n"
            "• уведомления\n\n"
            "Это снижает нагрузку на менеджеров."
        )
    return (
        "Это нормально, если пока нет точной формулировки.\n\n"
        "Часто начинают с простого бота и постепенно расширяют функционал."
    )

# ================== ПОДТВЕРЖДЕНИЕ ==================
async def show_confirm(message: Message, state: FSMContext):
    data = await state.get_data()
    features = data.get("features", [])
    features_str = ", ".join(features) if features else "—"

    text = (
        "Проверьте, пожалуйста:\n\n"
        f"Формат: {data.get('context', '—')}\n"
        f"Цель: {data.get('goal', '—')}\n"
        f"Функции: {features_str}\n"
        f"Примеры: {data.get('examples', '—')}\n"
        f"Сроки: {data.get('timeline', '—')}\n"
        f"Комментарий: {data.get('comment', '—')}\n"
        f"Контакт: {data.get('contact', '—')}\n\n"
        "Отправить заявку?"
    )

    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ Отправить")],
            [KeyboardButton(text="🔄 Изменить")],
        ],
        resize_keyboard=True
    )

    await message.answer(text, reply_markup=keyboard)
    await state.set_state(LeadForm.confirm)
    logger.info(f"FSM → confirm | {user_tag(message)}")

# ================== ОТПРАВКА ЗАЯВКИ (с антиспамом) ==================
@dp.message(LeadForm.confirm)
async def submit(message: Message, state: FSMContext):
    if message.text == "🔄 Изменить":
        logger.info(f"ACTION edit | {user_tag(message)}")
        await state.clear()
        await start(message, state)
        return

    if message.text != "✅ Отправить":
        await message.answer("Нажмите кнопку ✅ Отправить или 🔄 Изменить.")
        return

    allowed, remain = can_submit(message.from_user.id)
    if not allowed:
        logger.info(f"SPAM_BLOCK submit | {user_tag(message)} | remain={remain}s")
        await message.answer(
            "Вы уже отправляли заявку недавно.\n"
            f"Попробуйте снова через {fmt_seconds_to_mmss(remain)}.",
            reply_markup=ReplyKeyboardMarkup(
                keyboard=[[KeyboardButton(text="🔄 Начать заново")]],
                resize_keyboard=True
            )
        )
        await state.clear()
        return

    mark_submitted(message.from_user.id)

    data = await state.get_data()
    features = data.get("features", [])
    logger.info(f"ACTION send | {user_tag(message)}")

    auto = build_auto_reply(data.get("goal", ""), features)
    await message.answer(auto)

    admin_text = (
        "📥 Новая заявка\n\n"
        f"Контекст: {data.get('context', '—')}\n"
        f"Цель: {data.get('goal', '—')}\n"
        f"Функции: {', '.join(features) if features else '—'}\n"
        f"Примеры: {data.get('examples', '—')}\n"
        f"Сроки: {data.get('timeline', '—')}\n"
        f"Комментарий: {data.get('comment', '—')}\n"
        f"Контакт: {data.get('contact', '—')}\n"
        f"Клиент: {user_tag(message)}"
    )

    try:
        await bot.send_message(ADMIN_ID, admin_text)
        logger.info(f"ADMIN_SEND_OK | {user_tag(message)}")
    except Exception as e:
        logger.exception(f"ADMIN_SEND_FAIL | {user_tag(message)} | err={e}")

    await message.answer(
        "Заявка отправлена 👍\n"
        "Я свяжусь с вами с предложением решения.",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="🔄 Начать заново")]],
            resize_keyboard=True
        )
    )
    await state.clear()

# ================== RESTART кнопка ==================
@dp.message(F.text == "🔄 Начать заново")
async def restart(message: Message, state: FSMContext):
    logger.info(f"RESTART | {user_tag(message)}")
    await state.clear()
    await start(message, state)

# ================== FALLBACK (если чат очищен / пользователь написал что-то не то) ==================
@dp.message()
async def fallback(message: Message, state: FSMContext):
    """
    Авто-старт: если пользователь написал что-то после очистки чата
    и мы НЕ находимся в FSM, то запускаем стартовый экран так,
    чтобы человеку не нужно было вручную вводить /start.

    Важно: этот хендлер должен быть ПОСЛЕДНИМ и НЕ должен перекрывать /start.
    """
    current_state = await state.get_state()

    # Если пользователь в процессе заполнения формы — не мешаем
    if current_state is not None:
        return

    # Если это команда (/start и т.п.) — пусть обработают командные хендлеры
    if message.text and message.text.startswith("/"):
        return

    # Запускаем стартовый сценарий (покажет приветствие + кнопку "🚀 Продолжить")
    await start(message, state)

# ================== RUN ==================
async def main():
    logger.info("Bot started polling...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
