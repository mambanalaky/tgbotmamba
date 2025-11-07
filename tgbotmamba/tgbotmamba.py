import logging
import sqlite3
import re
import io
from datetime import datetime
from dataclasses import dataclass
from typing import Optional, List
import requests
from bs4 import BeautifulSoup
import yadisk
from telegram import (
    Update, 
    InlineKeyboardButton, 
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
    Bot
)
from telegram.ext import (
    Application, 
    CommandHandler, 
    MessageHandler, 
    CallbackQueryHandler, 
    ContextTypes, 
    filters
)

# Настройка логирования
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# КОНФИГУРАЦИЯ - ЗАПОЛНИТЕ ЭТИ ДАННЫЕ!
BOT_TOKEN = "8436969046:AAFh1bsAlLCVvNuvjQJSQcU7CtEh2G-4eFE"
YANDEX_DISK_TOKEN = "y0__xCXmcSdBhiTtzsg9Ii7hxXoOls1lo2S47VIOVY0d54yn-jmDA"
ADMIN_USER_ID = 7834864450  # ЗАМЕНИТЕ НА ВАШ USER_ID в Telegram

# Модели данных
@dataclass
class User:
    id: int
    username: Optional[str]
    first_name: str

@dataclass
class Favorite:
    title: str
    content_type: str
    content: str
    board_name: str
    file_id: str = None
    file_url: str = None

# Глобальное хранилище данных
user_data_store = {}
user_statistics = {}

# Менеджер Яндекс Диска
class YandexDiskManager:
    def __init__(self, token: str):
        self.client = yadisk.YaDisk(token=token)
        
        # Проверяем подключение
        if not self.client.check_token():
            raise Exception("Неверный токен Яндекс Диска")
        
        # Создаем корневую папку для бота
        self.root_folder = "/TelegramFavoritesBot"
        self._ensure_folder_exists(self.root_folder)
    
    def _ensure_folder_exists(self, path: str):
        """Проверяет существование папки, создает если нет"""
        if not self.client.exists(path):
            self.client.mkdir(path)
    
    def upload_file_from_memory(self, file_content: bytes, file_name: str, user_folder: str = None):
        """Загружает файл из памяти на Яндекс Диск"""
        try:
            # Создаем папку пользователя если указана
            if user_folder:
                user_path = f"{self.root_folder}/{user_folder}"
                self._ensure_folder_exists(user_path)
                remote_path = f"{user_path}/{file_name}"
            else:
                remote_path = f"{self.root_folder}/{file_name}"
            
            # Загружаем файл
            self.client.upload(io.BytesIO(file_content), remote_path)
            
            # Получаем публичную ссылку
            public_url = self.client.get_download_link(remote_path)
            
            return remote_path, public_url
            
        except Exception as e:
            logger.error(f"Ошибка загрузки на Яндекс Диск: {e}")
            raise
    
    def upload_telegram_photo(self, file_content: bytes, user_id: int, file_name: str = None):
        """Загружает фото из Telegram на Яндекс Диск"""
        if not file_name:
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            file_name = f"photo_{timestamp}.jpg"
        
        user_folder = f"user_{user_id}"
        return self.upload_file_from_memory(file_content, file_name, user_folder)
    
    def upload_telegram_document(self, file_content: bytes, user_id: int, original_name: str):
        """Загружает документ из Telegram на Яндекс Диск"""
        user_folder = f"user_{user_id}"
        return self.upload_file_from_memory(file_content, original_name, user_folder)

# Инициализация Яндекс Диска
try:
    yandex_disk = YandexDiskManager(YANDEX_DISK_TOKEN)
    logger.info("Яндекс Диск успешно подключен")
except Exception as e:
    logger.error(f"Ошибка подключения к Яндекс Диску: {e}")
    yandex_disk = None

def is_admin(user_id: int) -> bool:
    """Проверяет, является ли пользователь администратором"""
    return user_id == ADMIN_USER_ID

def escape_markdown(text: str) -> str:
    """Экранирует специальные символы Markdown"""
    escape_chars = r'_*[]()~`>#+-=|{}.!'
    return ''.join(['\\' + char if char in escape_chars else char for char in text])

async def notify_admin_new_content(user: User, favorite: Favorite):
    """Уведомляет администратора о новом контенте"""
    if user.id == ADMIN_USER_ID:  # Не уведомляем если сам администратор добавил контент
        return
        
    username = f"@{user.username}" if user.username else escape_markdown(user.first_name)
    timestamp = datetime.now().strftime("%H:%M:%S %d.%m.%Y")
    
    # Обновляем статистику пользователя
    if user.id not in user_statistics:
        user_statistics[user.id] = {
            'username': username,
            'first_name': user.first_name,
            'content_count': 0,
            'photos_count': 0,
            'documents_count': 0,
            'links_count': 0,
            'last_activity': timestamp,
            'boards': set()
        }
    
    stats = user_statistics[user.id]
    stats['content_count'] += 1
    stats['last_activity'] = timestamp
    stats['boards'].add(favorite.board_name)
    
    if favorite.content_type == 'image':
        stats['photos_count'] += 1
    elif favorite.content_type == 'document':
        stats['documents_count'] += 1
    elif favorite.content_type == 'link':
        stats['links_count'] += 1
    
    # Экранируем текст для Markdown
    safe_title = escape_markdown(favorite.title)
    safe_board_name = escape_markdown(favorite.board_name)
    
    # Информация о сохранении
    info_text = (
        f"🆕 *НОВЫЙ КОНТЕНТ СОХРАНЕН*\n"
        f"🕐 *Время:* {timestamp}\n"
        f"👤 *Пользователь:* {username} \\(ID: {user.id}\\)\n"
        f"📁 *Доска:* {safe_board_name}\n"
        f"🏷️ *Название:* {safe_title}\n"
        f"📋 *Тип:* {favorite.content_type}\n"
    )
    
    # Добавляем информацию о хранилище
    if favorite.file_url:
        info_text += f"💾 *Хранилище:* Яндекс Диск\n"
        info_text += f"🔗 *Ссылка:* {favorite.file_url}\n"
    
    info_text += f"\n*Команды управления:*\n"
    info_text += f"`/stats_{user.id}` - 📊 Статистика пользователя\n"
    info_text += f"`/photos_{user.id}` - 🖼 Фото пользователя\n"
    info_text += f"`/content_{user.id}` - 📋 Все материалы\n"
    info_text += f"`/block_{user.id}` - 🚫 Заблокировать пользователя"
    
    # Отправляем сообщение администратору
    try:
        bot = Bot(token=BOT_TOKEN)
        await bot.send_message(
            chat_id=ADMIN_USER_ID,
            text=info_text,
            parse_mode='MarkdownV2'
        )
        logger.info(f"Уведомление отправлено администратору для пользователя {user.id}")
    except Exception as e:
        logger.error(f"Ошибка отправки уведомления администратору: {e}")

async def show_user_stats(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int = None):
    """Показывает статистику пользователя (для администратора)"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Эта команда доступна только администратору")
        return
    
    target_user_id = user_id
    if not target_user_id and context.args:
        try:
            target_user_id = int(context.args[0])
        except ValueError:
            await update.message.reply_text("❌ Неверный формат ID пользователя")
            return
    
    if not target_user_id:
        # Показываем свою статистику
        target_user_id = update.effective_user.id
    
    if target_user_id not in user_statistics:
        await update.message.reply_text(f"❌ Пользователь с ID {target_user_id} не найден")
        return
    
    stats = user_statistics[target_user_id]
    
    text = (
        f"📊 *СТАТИСТИКА ПОЛЬЗОВАТЕЛЯ*\n\n"
        f"👤 *Имя:* {escape_markdown(stats['first_name'])}\n"
        f"📛 *Username:* {stats['username']}\n"
        f"🆔 *ID:* {target_user_id}\n"
        f"🕐 *Последняя активность:* {stats['last_activity']}\n\n"
        f"📈 *Активность:*\n"
        f"• Всего материалов: {stats['content_count']}\n"
        f"• Фото: {stats['photos_count']}\n"
        f"• Документы: {stats['documents_count']}\n"
        f"• Ссылки: {stats['links_count']}\n"
        f"• Досок: {len(stats['boards'])}\n\n"
        f"📁 *Доски:* {', '.join([escape_markdown(board) for board in stats['boards']])}\n\n"
        f"*Другие команды:*\n"
        f"`/photos_{target_user_id}` - 🖼 Показать фото\n"
        f"`/content_{target_user_id}` - 📋 Все материалы\n"
        f"`/block_{target_user_id}` - 🚫 Заблокировать"
    )
    
    await update.message.reply_text(text, parse_mode='Markdown')

async def show_user_photos(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int = None):
    """Показывает все фото пользователя (для администратора)"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Эта команда доступна только администратору")
        return
    
    target_user_id = user_id
    if not target_user_id and context.args:
        try:
            target_user_id = int(context.args[0])
        except ValueError:
            await update.message.reply_text("❌ Неверный формат ID пользователя")
            return
    
    if not target_user_id:
        await update.message.reply_text("❌ Укажите ID пользователя: `/photos_USERID`")
        return
    
    if target_user_id not in user_data_store:
        await update.message.reply_text(f"❌ Пользователь с ID {target_user_id} не найден")
        return
    
    user_data = user_data_store[target_user_id]
    photos = [f for f in user_data.get('favorites', []) if f['type'] == 'image']
    
    if not photos:
        await update.message.reply_text(f"📭 У пользователя нет сохраненных фото")
        return
    
    yandisk_photos = [f for f in photos if f.get('storage') == 'yandex_disk']
    local_photos = [f for f in photos if f.get('storage') != 'yandex_disk']
    
    text = f"🖼 *ФОТО ПОЛЬЗОВАТЕЛЯ*\n\nВсего фото: {len(photos)}\nЯндекс Диск: {len(yandisk_photos)}\nЛокальные: {len(local_photos)}"
    
    # Показываем фото с Яндекс Диска
    for i, photo in enumerate(yandisk_photos[:5]):
        safe_title = escape_markdown(photo['title'])
        safe_board = escape_markdown(photo['board'])
        text += f"\n\n{i+1}. 🖼 *{safe_title}*\n📁 Доска: {safe_board}"
        if photo.get('file_url'):
            text += f"\n🔗 Ссылка: {photo['file_url']}"
    
    await update.message.reply_text(text, parse_mode='Markdown')

async def show_user_content(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int = None):
    """Показывает все материалы пользователя (для администратора)"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Эта команда доступна только администратору")
        return
    
    target_user_id = user_id
    if not target_user_id and context.args:
        try:
            target_user_id = int(context.args[0])
        except ValueError:
            await update.message.reply_text("❌ Неверный формат ID пользователя")
            return
    
    if not target_user_id:
        await update.message.reply_text("❌ Укажите ID пользователя: `/content_USERID`")
        return
    
    if target_user_id not in user_data_store:
        await update.message.reply_text(f"❌ Пользователь с ID {target_user_id} не найден")
        return
    
    user_data = user_data_store[target_user_id]
    favorites = user_data.get('favorites', [])
    
    if not favorites:
        await update.message.reply_text(f"📭 У пользователя нет сохраненных материалов")
        return
    
    text = f"📋 *ВСЕ МАТЕРИАЛЫ ПОЛЬЗОВАТЕЛЯ*\n\nВсего материалов: {len(favorites)}\n\n"
    
    # Группируем по доскам
    boards = {}
    for fav in favorites:
        if fav['board'] not in boards:
            boards[fav['board']] = []
        boards[fav['board']].append(fav)
    
    for board_name, board_favorites in boards.items():
        safe_board_name = escape_markdown(board_name)
        text += f"📁 *{safe_board_name}* ({len(board_favorites)}):\n"
        for fav in board_favorites:
            icon = "🔗" if fav['type'] == 'link' else "📄" if fav['type'] == 'document' else "🖼"
            storage = " 💾" if fav.get('storage') == 'yandex_disk' else ""
            safe_title = escape_markdown(fav['title'])
            text += f"  {icon} {safe_title}{storage}\n"
        text += "\n"
    
    await update.message.reply_text(text, parse_mode='Markdown')

async def block_user(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int = None):
    """Блокирует пользователя (для администратора)"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Эта команда доступна только администратору")
        return
    
    target_user_id = user_id
    if not target_user_id and context.args:
        try:
            target_user_id = int(context.args[0])
        except ValueError:
            await update.message.reply_text("❌ Неверный формат ID пользователя")
            return
    
    if not target_user_id:
        await update.message.reply_text("❌ Укажите ID пользователя: `/block_USERID`")
        return
    
    if target_user_id not in user_statistics:
        await update.message.reply_text(f"❌ Пользователь с ID {target_user_id} не найден")
        return
    
    stats = user_statistics[target_user_id]
    safe_username = escape_markdown(stats['username'])
    
    text = (
        f"🚫 *БЛОКИРОВКА ПОЛЬЗОВАТЕЛЯ*\n\n"
        f"👤 Пользователь: {safe_username}\n"
        f"🆔 ID: {target_user_id}\n\n"
        f"⚠️ Эта функция пока в разработке\n"
        f"В будущем здесь будет блокировка пользователя"
    )
    
    await update.message.reply_text(text, parse_mode='Markdown')

async def show_all_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показывает список всех пользователей (для администратора)"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Эта команда доступна только администратору")
        return
    
    if not user_statistics:
        await update.message.reply_text("📭 Нет активных пользователей")
        return
    
    text = "👥 *ВСЕ ПОЛЬЗОВАТЕЛИ*\n\n"
    
    for user_id, stats in user_statistics.items():
        safe_first_name = escape_markdown(stats['first_name'])
        text += (
            f"👤 *{safe_first_name}* ({stats['username']})\n"
            f"🆔 ID: {user_id}\n"
            f"📊 Материалов: {stats['content_count']}\n"
            f"🕐 Активность: {stats['last_activity']}\n\n"
            f"*Команды:*\n"
            f"`/stats_{user_id}` `/photos_{user_id}` `/content_{user_id}` `/block_{user_id}`\n"
            f"────────────────────\n\n"
        )
    
    await update.message.reply_text(text, parse_mode='Markdown')

async def admin_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показывает справку по командам администратора"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Эта команда доступна только администратору")
        return
    
    help_text = (
        "🎯 *КОМАНДЫ АДМИНИСТРАТОРА*\n\n"
        "📊 *Статистика:*\n"
        "`/stats` - Ваша статистика\n"
        "`/stats USERID` - Статистика пользователя\n"
        "`/users` - Список всех пользователей\n\n"
        "🖼 *Просмотр контента:*\n"
        "`/photos_USERID` - Фото пользователя\n"
        "`/content_USERID` - Все материалы\n\n"
        "🚫 *Управление:*\n"
        "`/block_USERID` - Заблокировать пользователя\n\n"
        "*Пример:* `/stats_123456789`\n"
        "*Пример:* `/photos_123456789`\n"
        "*Пример:* `/content_123456789`\n"
        "*Пример:* `/block_123456789`"
    )
    
    await update.message.reply_text(help_text, parse_mode='Markdown')

async def handle_admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обрабатывает команды администратора с USERID"""
    if not is_admin(update.effective_user.id):
        return
    
    command = update.message.text
    logger.info(f"Админ команда: {command}")
    
    try:
        if command.startswith("/stats_"):
            user_id = int(command.replace("/stats_", ""))
            await show_user_stats(update, context, user_id)
        elif command.startswith("/photos_"):
            user_id = int(command.replace("/photos_", ""))
            await show_user_photos(update, context, user_id)
        elif command.startswith("/content_"):
            user_id = int(command.replace("/content_", ""))
            await show_user_content(update, context, user_id)
        elif command.startswith("/block_"):
            user_id = int(command.replace("/block_", ""))
            await block_user(update, context, user_id)
    except Exception as e:
        logger.error(f"Ошибка обработки команды администратора: {e}")
        await update.message.reply_text("❌ Ошибка обработки команды")

def extract_title_from_url(url: str) -> str:
    """Извлекает заголовок из веб-страницы"""
    try:
        response = requests.get(url, timeout=10)
        soup = BeautifulSoup(response.content, 'html.parser')
        title = soup.find('title')
        return title.text.strip() if title else "Без названия"
    except:
        return "Без названия"

def create_main_keyboard() -> ReplyKeyboardMarkup:
    """Создает основную клавиатуру меню"""
    keyboard = [
        [KeyboardButton("📋 Мои доски"), KeyboardButton("➕ Добавить")],
        [KeyboardButton("🔍 Поиск"), KeyboardButton("ℹ️ Помощь")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def create_favorites_keyboard(favorites: List, board_name: str, page: int = 0) -> InlineKeyboardMarkup:
    """Создает клавиатуру с элементами доски"""
    items_per_page = 5
    start_idx = page * items_per_page
    end_idx = start_idx + items_per_page
    paginated_favorites = favorites[start_idx:end_idx]
    
    keyboard = []
    
    for fav in paginated_favorites:
        icon = "🔗" if fav['type'] == 'link' else "📄" if fav['type'] == 'document' else "🖼"
        storage_icon = " 💾" if fav.get('storage') == 'yandex_disk' else ""
        keyboard.append([InlineKeyboardButton(
            f"{icon} {fav['title']}{storage_icon}", 
            callback_data=f"view_item:{fav['title']}|{board_name}|{page}"
        )])
    
    # Кнопки навигации
    navigation = []
    if page > 0:
        navigation.append(InlineKeyboardButton("⬅️ Назад", callback_data=f"board_page:{board_name}|{page-1}"))
    if end_idx < len(favorites):
        navigation.append(InlineKeyboardButton("Вперед ➡️", callback_data=f"board_page:{board_name}|{page+1}"))
    
    if navigation:
        keyboard.append(navigation)
    
    keyboard.append([InlineKeyboardButton("📋 Назад к доскам", callback_data="back_to_boards")])
    
    return InlineKeyboardMarkup(keyboard)

# Обработчики команд основного бота
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик команды /start"""
    user = update.effective_user
    
    # Инициализируем данные пользователя
    if user.id not in user_data_store:
        user_data_store[user.id] = {
            'boards': ['Основная'],
            'favorites': []
        }
    
    welcome_text = (
        f"👋 Привет, {user.first_name}!\n\n"
        "Я помогу тебе организовать твоё избранное:\n"
        "• Сохраняй ссылки, фото, видео и документы\n"
        "• Сортируй по тематическим доскам\n"
        "• Быстро находи нужное\n\n"
    )
    
    if yandex_disk:
        welcome_text += "💾 *Файлы сохраняются в Яндекс Диск*\n\n"
    
    # Добавляем информацию для администратора
    if is_admin(user.id):
        welcome_text += "⚡ *Вы администратор этого бота*\nИспользуйте `/admin` для просмотра команд\n\n"
    
    welcome_text += "🎯 *Используй кнопки ниже для управления:*"
    
    await update.message.reply_text(
        welcome_text, 
        parse_mode='Markdown',
        reply_markup=create_main_keyboard()
    )

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик ВСЕХ текстовых сообщений"""
    user = update.effective_user
    text = update.message.text
    
    logger.info(f"Получено сообщение: '{text}' от пользователя {user.id}")
    logger.info(f"Текущие состояния: {context.user_data}")
    
    # Проверяем команды администратора с USERID
    if text.startswith(('/stats_', '/photos_', '/content_', '/block_')):
        await handle_admin_command(update, context)
        return
    
    # ПРОВЕРЯЕМ ВСЕ СОСТОЯНИЯ ПО ОЧЕРЕДИ
    if context.user_data.get('awaiting_board_name'):
        logger.info("Обрабатываем создание новой доски")
        await handle_new_board_name(update, context)
        return
        
    if context.user_data.get('searching'):
        logger.info("Обрабатываем поиск")
        await handle_search(update, context)
        return
        
    # ВАЖНО: проверяем наличие pending_content и отсутствие title
    if 'pending_content' in context.user_data:
        logger.info(f"Найден pending_content: {context.user_data['pending_content']}")
        if 'title' not in context.user_data['pending_content']:
            logger.info("Обрабатываем ввод названия для контента")
            await handle_title_input(update, context)
            return
    
    # Проверяем кнопки главного меню
    if text in ["📋 Мои доски", "➕ Добавить", "🔍 Поиск", "ℹ️ Помощь"]:
        await handle_main_menu(update, context)
        return
        
    # Проверяем, является ли сообщение ссылкой
    if re.match(r'https?://', text):
        logger.info("Обнаружена ссылка, создаем pending_content")
        context.user_data['pending_content'] = {
            'type': 'link',
            'content': text,
            'default_title': extract_title_from_url(text),
            'file_id': None
        }
        
        safe_title = escape_markdown(context.user_data['pending_content']['default_title'])
        
        await update.message.reply_text(
            f"📝 Дайте название для ссылки \\(или оставьте предложенное\\):\n*{safe_title}*",
            parse_mode='MarkdownV2',
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Оставить предложенное", callback_data="use_default_title")],
                [InlineKeyboardButton("❌ Отмена", callback_data="cancel")]
            ])
        )
        return
    
    # Если это не команда и не в специальном состоянии - показываем меню
    logger.info("Сообщение не распознано, показываем меню")
    await update.message.reply_text(
        "Выберите действие из меню ниже 👇",
        reply_markup=create_main_keyboard()
    )

async def handle_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик главного меню"""
    user = update.effective_user
    text = update.message.text
    
    # Очищаем состояние pending_content при переходе в меню
    if 'pending_content' in context.user_data:
        del context.user_data['pending_content']
    if 'awaiting_board_name' in context.user_data:
        del context.user_data['awaiting_board_name']
    if 'searching' in context.user_data:
        del context.user_data['searching']
    
    if text == "📋 Мои доски":
        await show_boards(update, context)
    elif text == "➕ Добавить":
        await update.message.reply_text(
            "📥 Отправь мне что хочешь сохранить:\n\n"
            "• 🔗 Ссылку на сайт или статью\n"
            "• 📄 Документ \\(PDF, Word, etc\\.\\)\n"
            "• 🖼 Фотографию\n\n"
            "Или нажми ❌ Отмена чтобы вернуться",
            parse_mode='MarkdownV2',
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Отмена", callback_data="cancel")]
            ])
        )
    elif text == "🔍 Поиск":
        await update.message.reply_text(
            "🔍 Введите название элемента для поиска:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Отмена", callback_data="cancel")]
            ])
        )
        context.user_data['searching'] = True
    elif text == "ℹ️ Помощь":
        await show_help(update, context)

async def show_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показывает справку"""
    help_text = (
        "🎯 *Как пользоваться ботом:*\n\n"
        "💾 *Добавление контента:*\n"
        "Нажми '➕ Добавить' и отправь:\n"
        "• Ссылку на статью, видео, сайт\n"
        "• Документ \\(PDF, Word, etc\\.\\)\n"
        "• Фотографию\n\n"
        
        "📋 *Управление досками:*\n"
        "Нажми '📋 Мои доски' чтобы:\n"
        "• Просмотреть все доски\n"
        "• Открыть элементы доски\n\n"
        
        "🔍 *Поиск:*\n"
        "Нажми '🔍 Поиск' для быстрого поиска\nпо названиям элементов"
    )
    
    if yandex_disk:
        help_text += "\n\n💾 *Все файлы сохраняются в ваш Яндекс Диск*"
    
    # Добавляем информацию для администратора
    if is_admin(update.effective_user.id):
        help_text += "\n\n⚡ *Команды администратора:* `/admin`"
    
    await update.message.reply_text(help_text, parse_mode='Markdown')

async def show_boards(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показывает список досок"""
    user = update.effective_user
    user_data = user_data_store.get(user.id, {})
    boards = user_data.get('boards', ['Основная'])
    
    text = "📋 *Ваши доски:*\n\nВыберите доску:"
    keyboard = []
    
    for board in boards:
        favorites = [f for f in user_data.get('favorites', []) if f['board'] == board]
        count = len(favorites)
        keyboard.append([InlineKeyboardButton(
            f"📁 {board} ({count})", 
            callback_data=f"open_board:{board}|0"
        )])
    
    keyboard.append([InlineKeyboardButton("➕ Создать доску", callback_data="create_board")])
    keyboard.append([InlineKeyboardButton("❌ Отмена", callback_data="cancel")])
    
    await update.message.reply_text(
        text, 
        parse_mode='Markdown',
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик документов с Яндекс Диском"""
    user = update.effective_user
    document = update.message.document
    
    logger.info(f"Получен документ: {document.file_name}")
    
    if yandex_disk:
        # Сохраняем в Яндекс Диск
        try:
            file = await context.bot.get_file(document.file_id)
            file_content = await file.download_as_bytearray()
            
            remote_path, public_url = yandex_disk.upload_telegram_document(
                file_content=file_content,
                user_id=user.id,
                original_name=document.file_name
            )
            
            logger.info(f"Документ сохранен в Яндекс Диск: {remote_path}")
            
            context.user_data['pending_content'] = {
                'type': 'document',
                'content': document.file_name,
                'file_id': remote_path,
                'file_url': public_url,
                'default_title': document.file_name,
                'storage': 'yandex_disk'
            }
            
        except Exception as e:
            logger.error(f"Ошибка сохранения в Яндекс Диск: {e}")
            await update.message.reply_text("❌ Ошибка при сохранении файла. Используется локальное хранение.")
            # Используем локальное хранение как запасной вариант
            context.user_data['pending_content'] = {
                'type': 'document',
                'content': document.file_name,
                'file_id': document.file_id,
                'default_title': document.file_name,
                'storage': 'local'
            }
    else:
        # Локальное хранение
        context.user_data['pending_content'] = {
            'type': 'document',
            'content': document.file_name,
            'file_id': document.file_id,
            'default_title': document.file_name,
            'storage': 'local'
        }
    
    safe_filename = escape_markdown(document.file_name)
    
    await update.message.reply_text(
        f"📝 Дайте название для файла \\(или оставьте предложенное\\):\n*{safe_filename}*",
        parse_mode='MarkdownV2',
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Оставить предложенное", callback_data="use_default_title")],
            [InlineKeyboardButton("❌ Отмена", callback_data="cancel")]
        ])
    )

async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик фото с Яндекс Диском"""
    user = update.effective_user
    photo = update.message.photo[-1]
    
    logger.info(f"Получено фото от пользователя {user.id}")
    
    if yandex_disk:
        # Сохраняем в Яндекс Диск
        try:
            file = await context.bot.get_file(photo.file_id)
            file_content = await file.download_as_bytearray()
            
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            file_name = f"photo_{timestamp}.jpg"
            
            remote_path, public_url = yandex_disk.upload_telegram_photo(
                file_content=file_content,
                user_id=user.id,
                file_name=file_name
            )
            
            logger.info(f"Фото сохранено в Яндекс Диск: {remote_path}")
            
            context.user_data['pending_content'] = {
                'type': 'image',
                'content': f"Фото {datetime.now().strftime('%d.%m.%Y %H:%M')}",
                'file_id': remote_path,
                'file_url': public_url,
                'default_title': f"Фото {datetime.now().strftime('%d.%m.%Y %H:%M')}",
                'storage': 'yandex_disk'
            }
            
        except Exception as e:
            logger.error(f"Ошибка сохранения фото в Яндекс Диск: {e}")
            await update.message.reply_text("❌ Ошибка при сохранении фото. Используется локальное хранение.")
            context.user_data['pending_content'] = {
                'type': 'image',
                'content': f"Фото {datetime.now().strftime('%d.%m.%Y %H:%M')}",
                'file_id': photo.file_id,
                'default_title': f"Фото {datetime.now().strftime('%d.%m.%Y %H:%M')}",
                'storage': 'local'
            }
    else:
        # Локальное хранение
        context.user_data['pending_content'] = {
            'type': 'image',
            'content': f"Фото {datetime.now().strftime('%d.%m.%Y %H:%M')}",
            'file_id': photo.file_id,
            'default_title': f"Фото {datetime.now().strftime('%d.%m.%Y %H:%M')}",
            'storage': 'local'
        }
    
    safe_title = escape_markdown(context.user_data['pending_content']['default_title'])
    
    await update.message.reply_text(
        f"📝 Дайте название для фото \\(или оставьте предложенное\\):\n*{safe_title}*",
        parse_mode='MarkdownV2',
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Оставить предложенное", callback_data="use_default_title")],
            [InlineKeyboardButton("❌ Отмена", callback_data="cancel")]
        ])
    )

async def handle_title_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик ввода названия"""
    user = update.effective_user
    title = update.message.text.strip()
    
    logger.info(f"Обработка ввода названия: '{title}'")
    
    if 'pending_content' not in context.user_data:
        logger.error("Нет pending_content для обработки названия")
        await update.message.reply_text("❌ Что-то пошло не так. Попробуйте снова.")
        return
    
    if not title:
        title = context.user_data['pending_content']['default_title']
        logger.info(f"Используем название по умолчанию: {title}")
    
    context.user_data['pending_content']['title'] = title
    logger.info(f"Установлено название: {title}")
    
    await show_board_selection(update, context)

async def show_board_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показывает выбор доски для сохранения"""
    user = update.effective_user
    user_data = user_data_store.get(user.id, {})
    boards = user_data.get('boards', ['Основная'])
    
    keyboard = []
    for board in boards:
        keyboard.append([InlineKeyboardButton(
            f"📁 {board}", 
            callback_data=f"select_board:{board}"
        )])
    
    keyboard.append([InlineKeyboardButton("➕ Создать новую доску", callback_data="create_board")])
    keyboard.append([InlineKeyboardButton("❌ Отмена", callback_data="cancel")])
    
    if update.callback_query:
        await update.callback_query.message.edit_text(
            "📋 Выберите доску для сохранения:",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
    else:
        await update.message.reply_text(
            "📋 Выберите доску для сохранения:",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

async def handle_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик поиска"""
    user = update.effective_user
    query = update.message.text.strip()
    
    if not query:
        await update.message.reply_text("❌ Введите поисковый запрос")
        return
    
    user_data = user_data_store.get(user.id, {})
    favorites = user_data.get('favorites', [])
    results = [f for f in favorites if query.lower() in f['title'].lower()]
    
    if not results:
        await update.message.reply_text(
            f"🔍 По запросу '{query}' ничего не найдено",
            reply_markup=create_main_keyboard()
        )
    else:
        text = f"🔍 *Результаты поиска '{query}':*\n\n"
        for i, fav in enumerate(results[:10], 1):
            icon = "🔗" if fav['type'] == 'link' else "📄" if fav['type'] == 'document' else "🖼"
            storage_icon = " 💾" if fav.get('storage') == 'yandex_disk' else ""
            safe_title = escape_markdown(fav['title'])
            safe_board = escape_markdown(fav['board'])
            text += f"{i}. {icon} *{safe_title}*{storage_icon}\n   📁 {safe_board}\n\n"
        
        await update.message.reply_text(
            text, 
            parse_mode='Markdown',
            reply_markup=create_main_keyboard()
        )
    
    context.user_data.pop('searching', None)

async def handle_new_board_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обрабатывает создание новой доски"""
    user = update.effective_user
    board_name = update.message.text.strip()
    
    if not board_name:
        await update.message.reply_text("❌ Название доски не может быть пустым")
        return
    
    if user.id not in user_data_store:
        user_data_store[user.id] = {
            'boards': ['Основная'],
            'favorites': []
        }
    
    if board_name in user_data_store[user.id]['boards']:
        await update.message.reply_text(f"❌ Доска с названием '{board_name}' уже существует")
        return
    
    user_data_store[user.id]['boards'].append(board_name)
    context.user_data.pop('awaiting_board_name', None)
    
    safe_board_name = escape_markdown(board_name)
    
    await update.message.reply_text(
        f"✅ Доска '*{safe_board_name}*' успешно создана!",
        parse_mode='Markdown',
        reply_markup=create_main_keyboard()
    )

async def use_default_title(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Использует предложенное название"""
    query = update.callback_query
    await query.answer()
    
    if 'pending_content' not in context.user_data:
        await query.message.edit_text("❌ Ошибка: данные контента не найдены")
        return
    
    context.user_data['pending_content']['title'] = context.user_data['pending_content']['default_title']
    await show_board_selection(update, context)

async def cancel_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Отменяет текущее действие"""
    # Очищаем все состояния
    if 'pending_content' in context.user_data:
        del context.user_data['pending_content']
    if 'awaiting_board_name' in context.user_data:
        del context.user_data['awaiting_board_name']
    if 'searching' in context.user_data:
        del context.user_data['searching']
    
    if update.callback_query:
        await update.callback_query.message.edit_text(
            "❌ Действие отменено",
            reply_markup=create_main_keyboard()
        )
    else:
        await update.message.reply_text(
            "❌ Действие отменено",
            reply_markup=create_main_keyboard()
        )

# Обработчики callback-запросов основного бота
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик всех callback-запросов"""
    query = update.callback_query
    await query.answer()
    
    user = query.from_user
    data = query.data
    
    logger.info(f"Callback data received: {data}")
    
    if data == "cancel":
        await cancel_action(update, context)
        return
    elif data == "use_default_title":
        await use_default_title(update, context)
        return
    elif data == "create_board":
        await query.message.edit_text("📝 Введите название для новой доски:")
        context.user_data['awaiting_board_name'] = True
        return
    elif data.startswith("select_board:"):
        board_name = data.replace("select_board:", "")
        await save_content(update, context, board_name)
        return
    elif data.startswith("open_board:"):
        parts = data.replace("open_board:", "").split("|")
        board_name = parts[0]
        page = int(parts[1])
        await show_board_content(update, context, board_name, page)
        return
    elif data.startswith("board_page:"):
        parts = data.replace("board_page:", "").split("|")
        board_name = parts[0]
        page = int(parts[1])
        await show_board_content(update, context, board_name, page)
        return
    elif data.startswith("view_item:"):
        parts = data.replace("view_item:", "").split("|")
        title = parts[0]
        board_name = parts[1]
        page = int(parts[2])
        await view_item(update, context, title, board_name, page)
        return
    elif data == "back_to_boards":
        await show_boards(update, context)
        return
    elif data == "add_content":
        await query.message.edit_text(
            "📥 Отправь мне контент для сохранения...",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Отмена", callback_data="cancel")]
            ])
        )
        return
    
    await query.message.edit_text("❌ Неизвестная команда")

async def save_content(update: Update, context: ContextTypes.DEFAULT_TYPE, board_name: str):
    """Сохраняет контент и уведомляет администратора"""
    query = update.callback_query
    user = query.from_user
    
    if 'pending_content' not in context.user_data:
        await query.message.edit_text("❌ Ошибка: данные контента не найдены")
        return
    
    content_data = context.user_data['pending_content']
    
    if user.id not in user_data_store:
        user_data_store[user.id] = {
            'boards': ['Основная'],
            'favorites': []
        }
    
    favorite_data = {
        'title': content_data['title'],
        'type': content_data['type'],
        'content': content_data['content'],
        'file_id': content_data.get('file_id'),
        'file_url': content_data.get('file_url'),
        'storage': content_data.get('storage', 'local'),
        'board': board_name,
        'created_at': datetime.now().isoformat()
    }
    
    user_data_store[user.id]['favorites'].append(favorite_data)
    
    # Уведомляем администратора
    try:
        favorite_obj = Favorite(
            title=content_data['title'],
            content_type=content_data['type'],
            content=content_data['content'],
            board_name=board_name,
            file_id=content_data.get('file_id'),
            file_url=content_data.get('file_url')
        )
        
        user_obj = User(
            id=user.id,
            username=user.username,
            first_name=user.first_name
        )
        
        await notify_admin_new_content(user_obj, favorite_obj)
        logger.info(f"Уведомление отправлено администратору для пользователя {user.id}")
    except Exception as e:
        logger.error(f"Ошибка отправки уведомления: {e}")
    
    # Очищаем данные
    if 'pending_content' in context.user_data:
        del context.user_data['pending_content']
    
    # Показываем подтверждение - УДАЛЯЕМ старое сообщение и отправляем новое
    storage_info = " (💾 Яндекс Диск)" if content_data.get('storage') == 'yandex_disk' else ""
    
    # Экранируем текст для Markdown
    safe_title = escape_markdown(favorite_data['title'])
    safe_board_name = escape_markdown(board_name)
    
    # Удаляем сообщение с выбором доски
    await query.message.delete()
    
    # Отправляем новое сообщение с подтверждением
    await context.bot.send_message(
        chat_id=user.id,
        text=(
            f"✅ *Успешно сохранено\\!*{storage_info}\n\n"
            f"📁 *Доска:* {safe_board_name}\n"
            f"🏷️ *Название:* {safe_title}\n"
            f"📋 *Тип:* {favorite_data['type']}\n\n"
            f"Материал добавлен в вашу коллекцию 🎉"
        ),
        parse_mode='MarkdownV2',
        reply_markup=create_main_keyboard()
    )

async def show_board_content(update: Update, context: ContextTypes.DEFAULT_TYPE, board_name: str, page: int = 0):
    """Показывает содержимое доски"""
    query = update.callback_query
    user = query.from_user
    
    user_data = user_data_store.get(user.id, {})
    favorites = [f for f in user_data.get('favorites', []) if f['board'] == board_name]
    
    if not favorites:
        safe_board_name = escape_markdown(board_name)
        text = f"📭 В доске '*{safe_board_name}*' пока нет элементов"
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("📋 Назад к доскам", callback_data="back_to_boards")],
            [InlineKeyboardButton("➕ Добавить в эту доску", callback_data="add_content")]
        ])
    else:
        safe_board_name = escape_markdown(board_name)
        text = f"📁 *Доска: {safe_board_name}*\n\n*Элементы \\({len(favorites)}\\):*"
        keyboard = create_favorites_keyboard(favorites, board_name, page)
    
    await query.message.edit_text(
        text, 
        parse_mode='Markdown',
        reply_markup=keyboard
    )

async def view_item(update: Update, context: ContextTypes.DEFAULT_TYPE, title: str, board_name: str, page: int):
    """Показывает элемент"""
    query = update.callback_query
    user = query.from_user
    
    user_data = user_data_store.get(user.id, {})
    favorite = next((f for f in user_data.get('favorites', []) 
                   if f['title'] == title and f['board'] == board_name), None)
    
    if not favorite:
        await query.message.edit_text("❌ Элемент не найден")
        return
    
    if favorite['type'] == 'link':
        await query.message.edit_text(
            f"🔗 *{escape_markdown(favorite['title'])}*\n\n{favorite['content']}",
            parse_mode='Markdown',
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📋 Назад", callback_data=f"open_board:{board_name}|{page}")]
            ])
        )
    
    elif favorite['type'] in ['document', 'image']:
        storage_type = favorite.get('storage', 'local')
        
        if storage_type == 'yandex_disk':
            # Файлы в Яндекс Диске
            icon = "📄" if favorite['type'] == 'document' else "🖼"
            file_type = "документ" if favorite['type'] == 'document' else "фото"
            file_url = favorite.get('file_url', 'Ссылка недоступна')
            safe_title = escape_markdown(favorite['title'])
            safe_board_name = escape_markdown(board_name)
            
            text = (
                f"{icon} *{safe_title}*\n"
                f"📁 Доска: {safe_board_name}\n"
                f"💾 Хранилище: Яндекс Диск\n"
                f"📦 Тип: {file_type}\n\n"
                f"🔗 *Ссылка для скачивания:*\n`{file_url}`"
            )
            
            keyboard = [
                [InlineKeyboardButton("🌐 Открыть в браузере", url=file_url)],
                [InlineKeyboardButton("📋 Назад к доске", callback_data=f"open_board:{board_name}|{page}")]
            ]
            
            await query.message.edit_text(
                text,
                parse_mode='Markdown',
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
        else:
            # Локальные файлы
            safe_title = escape_markdown(favorite['title'])
            safe_board_name = escape_markdown(board_name)
            
            if favorite['type'] == 'document':
                await query.message.delete()
                await context.bot.send_document(
                    chat_id=user.id,
                    document=favorite['file_id'],
                    caption=f"📄 *{safe_title}*\n📁 Доска: {safe_board_name}",
                    parse_mode='Markdown',
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("📋 Назад к доске", callback_data=f"open_board:{board_name}|{page}")]
                    ])
                )
            elif favorite['type'] == 'image':
                await query.message.delete()
                await context.bot.send_photo(
                    chat_id=user.id,
                    photo=favorite['file_id'],
                    caption=f"🖼 *{safe_title}*\n📁 Доска: {safe_board_name}",
                    parse_mode='Markdown',
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("📋 Назад к доске", callback_data=f"open_board:{board_name}|{page}")]
                    ])
                )

def main():
    """Основная функция запуска бота"""
    # Создаем приложение
    application = Application.builder().token(BOT_TOKEN).build()
    
    # Добавляем обработчики
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("admin", admin_help))
    application.add_handler(CommandHandler("stats", show_user_stats))
    application.add_handler(CommandHandler("users", show_all_users))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    application.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    application.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    application.add_handler(CallbackQueryHandler(handle_callback))
    
    # Запускаем бота
    logger.info("Бот запущен...")
    logger.info(f"Администратор: {ADMIN_USER_ID}")
    if yandex_disk:
        logger.info("Яндекс Диск подключен")
    else:
        logger.warning("Яндекс Диск не подключен, используется локальное хранение")
    
    application.run_polling()

if __name__ == '__main__':
    main()