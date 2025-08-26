import os
import requests
from bs4 import BeautifulSoup
import telebot
import random
from openai import OpenAI
import threading
from PIL import Image
import io
import re
from datetime import datetime
from telebot import types
from matrix_module import calculate_matrix
import time
import traceback
from dotenv import load_dotenv

# 1) Загружаем .env (только если ты используешь python‑dotenv)
load_dotenv()

# 2) Читаем переменные, без «запасного» значения
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("Не задана переменная окружения TELEGRAM_BOT_TOKEN")

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
if not OPENROUTER_API_KEY:
    raise RuntimeError("Не задана переменная окружения OPENROUTER_API_KEY")

MAGEIA_BASE = "https://www.mageia.ru"
MAGEIA_URL = f"{MAGEIA_BASE}/arkany.html"

# Инициализация бота и OpenRouter-клиента
if ":" not in BOT_TOKEN:
    raise RuntimeError("Неправильный TELEGRAM_BOT_TOKEN: нет двоеточия")
bot = telebot.TeleBot(BOT_TOKEN)
client = OpenAI(base_url="https://openrouter.ai/api/v1", api_key=OPENROUTER_API_KEY)

# Хранилище состояний пользователей
USER_DATA = {}
major_arcana = []  # будут загружены в фоне

# Утилита для выбора n уникальных карт с возможностью переворота
# Возвращает список словарей: name, image_url, reversed(bool)
def draw_unique_cards(n=1):
    if len(major_arcana) < n:
        return None
    sampled = random.sample(major_arcana, n)
    result = []
    for card in sampled:
        is_reversed = random.choice([False, True])
        result.append({
            'name': card['name'],
            'image_url': card['image_url'],
            'reversed': is_reversed
        })
    return result

# Функция отправки фото с учётом переворота
# cid — chat id, card — результат draw_unique_cards()[i]
def send_card_photo(cid, card):
    img_data = requests.get(card['image_url']).content
    if card['reversed']:
        img = Image.open(io.BytesIO(img_data))
        img = img.rotate(180, expand=True)
        bio = io.BytesIO()
        img.save(bio, format='JPEG')
        bio.seek(0)
        bot.send_photo(cid, bio)
    else:
        bot.send_photo(cid, card['image_url'])

# Парсер карт из Mageia
def fetch_cards_from_mageia(url: str):
    headers = {"User-Agent": "Mozilla/5.0"}
    resp = requests.get(url, headers=headers, timeout=10)
    resp.raise_for_status()
    main_soup = BeautifulSoup(resp.text, "html.parser")

    cards = []
    for h2 in main_soup.find_all("h2"):
        link = h2.find("a", href=True)
        if not link:
            continue
        title = h2.get_text(strip=True)
        detail_url = link["href"]
        if detail_url.startswith("/"):
            detail_url = MAGEIA_BASE + detail_url
        try:
            d = requests.get(detail_url, headers=headers, timeout=10)
            d.raise_for_status()
            ds = BeautifulSoup(d.text, "html.parser")
            img = ds.find("article")
            img = img.find("img") if img else ds.find("img")
            if not img or not img.get("src"):
                raise RuntimeError("изображение не найдено")
            img_url = img["src"]
            if img_url.startswith("//"):
                img_url = "https:" + img_url
            elif img_url.startswith("/"):
                img_url = MAGEIA_BASE + img_url
            cards.append({"name": title, "image_url": img_url})
        except Exception as e:
            print(f"Warning: не удалось обработать {detail_url}: {e}")
    if not cards:
        raise RuntimeError("Не удалось найти ни одной карточки")
    return cards

# Фоновая загрузка арканов
def load_arcana_background():
    global major_arcana
    try:
        print("Запуск фоновой загрузки арканов...")
        major_arcana = fetch_cards_from_mageia(MAGEIA_URL)
        print(f"Загружено арканов: {len(major_arcana)}")
    except Exception as e:
        print(f"Error loading cards: {e}")

# Утилиты по обработке текста
def split_long_message(text, max_length=4096):
    if len(text) <= max_length:
        return [text]
    parts, idx = [], 0
    while idx < len(text):
        part = text[idx:idx+max_length]
        cut = part.rfind("\n")
        if cut != -1:
            parts.append(part[:cut])
            idx += cut
        else:
            parts.append(part)
            idx += max_length
    return parts

def edit_response(text):
    if not text:
        return ""

    # Убираем спецсимволы Markdown и длинные тире
    text = text.replace("*", "").replace("#", "")
    text = re.sub(r'-{3,}', '', text)

    existing_divider = "🌕🌖🌗🌘🌑🌒🌓🌔🌙"
    # Удаляем все вхождения разделителя, чтобы потом вставить «чистое»
    text = text.replace(existing_divider, '')

    # Нормализуем любые множественные пустые строки до двух подряд
    text = re.sub(r'\n{3,}', '\n\n', text)

    # Вставляем разделитель с ровно одним пустым рядом до и после
    text = re.sub(
        r'\n*\Q{div}\E\n*'.replace(r'\Q', '').replace(r'\E', '').format(div=re.escape(existing_divider)),
        f'\n\n{existing_divider}\n\n',
        text
    )

    # Убираем ведущие/концевые пробелы и пустые строки
    text = text.strip()

    # Разбиваем на абзацы (по двум и более \n подряд) и сразу отфильтровываем пустые
    paragraphs = [p.strip() for p in re.split(r'\n{2,}', text) if p.strip()]

    formatted = []
    heading_patterns = [
        r'^(\d+\.\s*Карта\s*\d+.*?:)',
        r'^(Символика.*?:)',
        r'^(Что\s+это\s+значит.*?:)',
        r'^(Рекомендации.*?:)',
        r'^(Итог:)',
    ]

    # Проставляем эмодзи-хедеры
    for para in paragraphs:
        lines = para.split("\n")
        for i, line in enumerate(lines):
            for pat in heading_patterns:
                if re.match(pat, line.strip(), flags=re.IGNORECASE):
                    lines[i] = f"🌙✨ {line.strip()} ✨🌙"
                    break
        formatted.append("\n".join(lines))

    # Собираем назад с ровно двумя \n вокруг разделителя
    return f"\n\n{existing_divider}\n\n".join(formatted)


# Генерация запроса к OpenRouter с учётом положения карты и контекста

def get_openrouter_interpretation(query, cards, context):
    base = (
        "Ты — опытный таролог и виртуальный помощник. "
        "Сформируй развёрнутую интерпретацию расклада Таро по следующим правилам."
    )
    def fmt(card, role=None):
        pos = "перевёрнута" if card['reversed'] else "прямо"
        text = f"{card['name']} ({pos})"
        return f"{role}: {text}" if role else text

    if context == "натальной карты":
        # Используем данные пользователя вместо карт
        prompt = (
            f"{base}\n\n**Натальная карта**\n"
            f"Дата рождения: {query['date']}.\n"
            f"Время рождения: {query['time']}.\n"
            f"Место рождения: {query['place']}.\n"
            "Интерпретация: подробно опиши влияние небесных аспектов на личность и судьбу."
        )
    elif context == "расклад на сегодня":
        prompt = f"{base}\n\n**Расклад на сегодня**\n{fmt(cards[0], 'Карта')}.\nИнтерпретация: дай краткий совет или предупреждение на сегодня."
    elif context == "вопрос к колоде":
        prompt = f"{base}\n\n**Вопрос к колоде**\nВопрос: {query}.\n{fmt(cards[0], 'Карта')}.\nИнтерпретация: дай максимально чёткий ответ на заданный вопрос."
    elif context == "отношения":
        prompt = (
            f"{base}\n\n**Расклад «Отношения»**\n"
            f"{fmt(cards[0], 'Карта 1 (прошлое)')}.\n"
            f"{fmt(cards[1], 'Карта 2 (настоящее)')}.\n"
            f"{fmt(cards[2], 'Карта 3 (будущее)')}.\n"
            "Интерпретация: подробно опиши, как каждая карта отражает позицию, и дай рекомендации."
        )
    elif context == "денежный поток":
        prompt = (
            f"{base}\n\n**Расклад «Денежный поток»**\n"
            f"{fmt(cards[0], 'Карта 1 (прошлое)')}.\n"
            f"{fmt(cards[1], 'Карта 2 (настоящее)')}.\n"
            f"{fmt(cards[2], 'Карта 3 (будущее)')}.\n"
            "Интерпретация: подробно опиши, как каждая карта отражает движение денег в жизни клиента, и дай практические рекомендации по улучшению его финансового потока."
        )
    elif context == "совместимость":
        prompt = (
            f"{base}\n\n**Расклад «Совместимость»**\n"
            f"{fmt(cards[0], 'Карта 1 (я)')}.\n"
            f"{fmt(cards[1], 'Карта 2 (партнёр)')}.\n"
            f"{fmt(cards[2], 'Карта 3 (совет)')}.\n"
            "Интерпретация: объясни, что показывает каждая карта, и дай рекомендации."
        )
    else:
        names = ", ".join(fmt(c) for c in cards)
        prompt = f"{base}\nДай интерпретацию для контекста: {context}, карты: {names}."

    try:
        resp = client.chat.completions.create(
            model="deepseek/deepseek-r1:free",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=3500,
            temperature=0.7
        )
        return edit_response(resp.choices[0].message.content)
    except Exception as e:
        return f"Ошибка при запросе к OpenRouter: {e}"

# Клавиатура
def create_markup():
    mk = types.InlineKeyboardMarkup()
    mk.row(
        types.InlineKeyboardButton("Спросить колоду♣", callback_data="question"),
        types.InlineKeyboardButton("Отношения❤", callback_data="relations")
    )
    mk.row(
        types.InlineKeyboardButton("Совместимость♦", callback_data="compatibility"),
        types.InlineKeyboardButton("Расклад на сегодня♠", callback_data="today")
    )
    mk.row(types.InlineKeyboardButton("Натальная карта🪐", callback_data="natal_chart"))

    mk.row(
        types.InlineKeyboardButton("Матрица судьбы🔮", callback_data="matrix")
    )

    mk.row(
        types.InlineKeyboardButton("Денежный поток💰", callback_data="cashflow")
    )

    return mk
#Натальная карта

USER_DATA: dict[int, dict] = {}

@bot.callback_query_handler(func=lambda c: c.data == 'matrix')
def on_matrix(call):
    chat_id = call.message.chat.id
    bot.answer_callback_query(call.id)
    bot.send_message(chat_id, "Введите ваше имя:")
    USER_DATA[chat_id] = {'state': 'matrix_name'}

@bot.message_handler(func=lambda m: (
    m.chat.id in USER_DATA and
    USER_DATA[m.chat.id].get('state','').startswith('matrix_')
))
def on_matrix_steps(msg):
    chat_id = msg.chat.id
    text = msg.text.strip()
    state = USER_DATA[chat_id]['state']

    # 1) Валидация имени: только буквы и пробелы, не менее 2 символов
    if state == 'matrix_name':
        if not re.fullmatch(r"[A-Za-zА-Яа-яЁё\s\-]{2,}", text):
            bot.send_message(chat_id,
                "Имя должно содержать только буквы (и, при необходимости, пробел или дефис),\n"
                "и быть не короче 2 символов. Пожалуйста, введите имя ещё раз:")
            return

        USER_DATA[chat_id]['name'] = text
        USER_DATA[chat_id]['state'] = 'matrix_dob'
        bot.send_message(chat_id, "Введите дату рождения (дд.мм.гггг):")
        return

    # 2) Валидация даты: формат дд.мм.гггг, корректная дата
    if state == 'matrix_dob':
        try:
            dob = datetime.strptime(text, "%d.%m.%Y")
            # опционально: проверка, что дата не в будущем
            if dob > datetime.now():
                raise ValueError("Дата в будущем")
        except ValueError:
            bot.send_message(chat_id,
                "Неверный формат даты или дата неверна.\n"
                "Пожалуйста, введите дату рождения в формате дд.мм.гггг, например 05.11.1990:")
            return

        USER_DATA[chat_id]['dob'] = dob
        USER_DATA[chat_id]['state'] = 'matrix_gender'
        markup = types.ReplyKeyboardMarkup(
            one_time_keyboard=True,
            resize_keyboard=True
        )
        markup.add(types.KeyboardButton("Ж"), types.KeyboardButton("М"))
        bot.send_message(
            chat_id,
            "Укажите пол:",
            reply_markup=markup
        )
        return

    # 3) Пол уже валидируется на уровне кнопок, но можно стереть лишний ввод:
    if state == 'matrix_gender':
        if text not in ("Ж", "М"):
            bot.send_message(chat_id, "Пожалуйста, выберите «Ж» или «М» на клавиатуре.")
            return

        USER_DATA[chat_id]['gender'] = 'f' if text == "Ж" else 'm'
        bot.send_message(
            chat_id,
            "🔮 Выполняю расчёт матрицы судьбы…",
            reply_markup=types.ReplyKeyboardRemove()
        )
        result = calculate_matrix(USER_DATA[chat_id])
        bot.send_message(chat_id, result)
        USER_DATA.pop(chat_id, None)
        return

# Обработчики

@bot.message_handler(commands=["start"])
def cmd_start(msg):
    bot.send_message(msg.chat.id, "🐾 Привет! Я ТароБот 🔮", reply_markup=create_markup())

@bot.message_handler(content_types=["text"])
def handle_text(msg):
    cid, text = msg.chat.id, msg.text
    # Вопрос к колоде
    if cid in USER_DATA and USER_DATA[cid]["state"] == "awaiting_question":
        USER_DATA[cid]["question"] = text
        cards = draw_unique_cards(1)
        if not cards:
            bot.send_message(cid, "Карты ещё загружаются, попробуйте чуть позже.")
        else:
            card = cards[0]
            send_card_photo(cid, card)
            bot.send_message(cid, "Устанавливаю связь со звездами✨")
            interp = get_openrouter_interpretation(text, cards, "вопрос к колоде")
            for part in split_long_message(interp):
                bot.send_message(cid, part)
        bot.send_message(cid, "Выберите:", reply_markup=create_markup())
        USER_DATA.pop(cid, None)
        return

    # Натальная карта
    if cid in USER_DATA:
        state = USER_DATA[cid]["state"]
        if state == "awaiting_birth_date":
            USER_DATA[cid]["date"] = text
            bot.send_message(cid, "Укажите время рождения (например, 14:30):")
            USER_DATA[cid]["state"] = "awaiting_birth_time"
            return
        if state == "awaiting_birth_time":
            USER_DATA[cid]["time"] = text
            bot.send_message(cid, "Укажите место рождения (город):")
            USER_DATA[cid]["state"] = "awaiting_birth_place"
            return
        if state == "awaiting_birth_place":
            USER_DATA[cid]["place"] = text
            # Формируем интерпретацию на основе данных рождения без карт
            bot.send_message(cid, "Устанавливаю связь со звездами✨")
            interp = get_openrouter_interpretation(
                {
                    'date': USER_DATA[cid]['date'],
                    'time': USER_DATA[cid]['time'],
                    'place': USER_DATA[cid]['place']
                },
                [],
                "натальной карты"
            )
            for part in split_long_message(interp):
                bot.send_message(cid, part)
            bot.send_message(cid, "Выберите:", reply_markup=create_markup())
            USER_DATA.pop(cid, None)
            return

    bot.send_message(cid, "Выберите опцию:", reply_markup=create_markup())

@bot.callback_query_handler(func=lambda c: True)
def cb_handler(call):
    cid = call.message.chat.id
    bot.answer_callback_query(call.id)

    if call.data == "question":
        bot.send_message(cid, "Что вы хотите спросить у колоды?")
        USER_DATA[cid] = {"state": "awaiting_question"}
        return

    if call.data in ("relations", "compatibility", "cashflow"):
        cards = draw_unique_cards(3)
        if not cards:
            bot.send_message(cid, "Карты ещё загружаются, попробуйте чуть позже.")
        else:
            bot.send_message(cid, "Ваши карты:")
            for c in cards:
                send_card_photo(cid, c)
            ctx = (
                "отношения" if call.data == "relations"
                else "совместимость" if call.data == "compatibility"
                else "денежный поток"
            )
            bot.send_message(cid, "Устанавливаю связь со звездами✨")
            interp = get_openrouter_interpretation(None, cards, ctx)
            for part in split_long_message(interp):
                bot.send_message(cid, part)
        bot.send_message(cid, "Выберите:", reply_markup=create_markup())
        return

    if call.data == "today":
        cards = draw_unique_cards(1)
        if not cards:
            bot.send_message(cid, "Карты ещё загружаются, попробуйте чуть позже.")
        else:
            bot.send_message(cid, "Карта дня:")
            card = cards[0]
            send_card_photo(cid, card)
            bot.send_message(cid, "Устанавливаю связь со звездами✨")
            interp = get_openrouter_interpretation(None, cards, "расклад на сегодня")
            for part in split_long_message(interp):
                bot.send_message(cid, part)
        bot.send_message(cid, "Выберите:", reply_markup=create_markup())
        return

    if call.data == "natal_chart":
        bot.send_message(cid, "Укажите дату рождения (например, 15.03.1990):")
        USER_DATA[cid] = {"state": "awaiting_birth_date"}
        return
def run_bot():
    while True:
        try:
            print("Старт polling()...")
            # увеличиваем таймаут long-polling до 90 сек
            bot.polling(none_stop=True, timeout=30, long_polling_timeout=30)
        except Exception:
            print("Неожиданная ошибка при polling():")
            traceback.print_exc()
            # перед перезапуском даём системе отдохнуть
            time.sleep(10)
        else:
            # polling() завершился без ошибок — перезапускаем через 10 сек
            print("polling() завершилось нормально — рестарт через 10 сек...")
            time.sleep(10)

if __name__ == "__main__":
    # Запускаем загрузку арканов в фоне
    threading.Thread(target=load_arcana_background, daemon=True).start()
    run_bot()
