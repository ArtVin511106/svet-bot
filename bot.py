import asyncio
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone

import aiohttp
from aiogram import Bot, Dispatcher
from aiogram.filters import Command
from aiogram.types import Message
from bs4 import BeautifulSoup

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = 1897891078
CHANNEL_USERNAME = "bahchysarai"
CHECK_INTERVAL = 15
LAST_ALERT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "last_alert.txt")

HOMOGLYPHS = str.maketrans("ABCEHKMOPTXacekopxy", "АВСЕНКМОРТХасекорху")

STREET_PATTERN = re.compile(r"\bсове[тц]ск(?:ая|ой|ую|ою)\b", re.IGNORECASE)
BAKHCHISARAI_CONTEXT = re.compile(
    r"(?:бахчисара|ул\.?\s*сове[тц]ск|улиц\w*\s+сове[тц]ск|фрунзе|рубин|панфилова|строительн|музыкальн|центральн)",
    re.IGNORECASE,
)
CENTER_PATTERN = re.compile(
    r"(?:"
    r"(?:бахчисара\w*.{0,25}центр|центр.{0,25}бахчисара\w*).{0,35}"
    r"(?:включ|отмен|отбой|перенес|возобнов|дали|появил|подан|свет|отключ)"
    r"|бахчисара\w*.{0,25}центральн\w*\s+част"
    r")",
    re.IGNORECASE | re.DOTALL,
)
CITY_EXPLICIT_PATTERN = re.compile(
    r"(?:"
    r"(?:обесточен\w*|отключен\w*).{0,40}(?:полностью|весь|все\s+потребители).{0,40}бахчисара"
    r"|(?:полностью|весь|по\s+всему|по\s+городу|все\s+потребители).{0,40}бахчисара\w*.{0,40}(?:обесточ|отключ|без\s+света|авари)"
    r"|аварийн\w*\s+(?:отключени\w*|работ\w*).{0,25}(?:в|по)\s+(?:г\.?\s*|городу\s*)?бахчисара"
    r"|(?:в|по)\s+(?:г\.?\s*|городу\s*)?бахчисара\w*.{0,35}аварийн\w*\s+(?:отключени\w*|работ\w*)"
    r"|(?:в|по)\s+(?:г\.?\s*|городу\s*)?бахчисара\w*.{0,25}(?:полностью|весь)\s+(?:обесточ|отключ|без\s+света)"
    r")",
    re.IGNORECASE | re.DOTALL,
)
CITY_SHORT_PATTERN = re.compile(
    r"(?:в|по)\s+(?:г\.?\s*|городу\s*)?бахчисара\w*.{0,40}(?:отключ|обесточ|нет\s+света|без\s+света|отсутствует\s+электро|авари)",
    re.IGNORECASE | re.DOTALL,
)
OTHER_DISTRICTS_PATTERN = re.compile(
    r"(?:микрорайон|мкр|новый\s+город|старый\s+город|кизяк|мичурин|ракитск|автостанц|автовокзал|староселье|симферопольск|промышленн)",
    re.IGNORECASE,
)
STAY_LIGHT_PATTERN = re.compile(
    r"(?:электричеств\w*|свет)\s+останет\w*.{0,120}\bсове[тц]ск",
    re.IGNORECASE | re.DOTALL,
)

CRIMEA_TZ = timezone(timedelta(hours=3))

TIME_RE = r"\b(?:[01]?\d|2[0-4])[:.][0-5]\d\b(?!\.\d{2,4})"
HOUR_OR_TIME = r"(?:[01]?\d|2[0-4])(?:[:.][0-5]\d)?(?!\.\d{2,4})"
NO_PLACE_AFTER = r"(?!\s*(?:микрорайон|мкр|д\.|дом|кв|ул|этаж|подъезд|четн|нечетн|%|кВт))"


def load_last_alert() -> str:
    if os.path.exists(LAST_ALERT_FILE):
        try:
            with open(LAST_ALERT_FILE, "r", encoding="utf-8") as f:
                text = f.read().strip()
                if text:
                    return text
        except OSError:
            pass
    return "Пока новых уведомлений не было."


def save_last_alert(text: str):
    try:
        with open(LAST_ALERT_FILE, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass


def normalize_text(text: str) -> str:
    return text.translate(HOMOGLYPHS)


def detect_target(norm_main: str, norm_full: str) -> str | None:
    if STREET_PATTERN.search(norm_full) and BAKHCHISARAI_CONTEXT.search(norm_full):
        return "ул. Советская"
    if CENTER_PATTERN.search(norm_main):
        return "центр Бахчисарая"
    if CITY_EXPLICIT_PATTERN.search(norm_main):
        return "весь Бахчисарай"
    if CITY_SHORT_PATTERN.search(norm_main) and not OTHER_DISTRICTS_PATTERN.search(norm_main):
        return "весь Бахчисарай"
    return None


def detect_status(text: str) -> str:
    norm = normalize_text(text)
    lower = norm.lower()
    has_outage = any(w in lower for w in ("будет отключ", "будут отключ", "будут обесточ"))

    if STAY_LIGHT_PATTERN.search(norm):
        return "💡 Свет останется"
    if any(w in lower for w in ("отмен", "отбой", "не будет отключ", "остается со свет", "остаётся со свет")) and not has_outage:
        return "✅ Отмена отключения"
    if any(w in lower for w in ("ожидаем", "ожидается", "вернется", "вернётся", "будет подан", "будет включ", "скоро включ")):
        return "⏳ Ожидается включение"
    if any(w in lower for w in ("включ", "возобнов", "дали свет", "свет дали", "появился свет", "появилась электро", "подано напряж", "запитан")):
        return "💡 Свет включили"
    if any(w in lower for w in ("ошибочн", "опечатк", "исправлен", "поправк")):
        return "⚠️ Исправление / уточнение"
    if any(w in lower for w in ("перенес", "перенос", "сдвига", "задержива", "затянул")):
        return "🔄 Перенос / задержка"
    if any(w in lower for w in ("изменен", "вместо")):
        return "⚠️ Изменение графика"
    if any(w in lower for w in ("аварийн", "авария", "обрыв", "перегрузк", "сбой")):
        return "⚠️ Аварийное отключение"
    if any(w in lower for w in ("отключен", "обесточен", "без света", "без электро")) and not has_outage:
        return "⚡ Свет уже отключён"
    return "⚡ Отключение света"


def format_time_line(text: str, post_time: str) -> str:
    time_range = re.search(
        rf"(?:(?:(?:с|от)\s*)?{TIME_RE}\s*(?:до|по|-|–|—)\s*{HOUR_OR_TIME}{NO_PLACE_AFTER}"
        rf"|\bс\s*{HOUR_OR_TIME}\s*(?:до|по|-|–|—)\s*{HOUR_OR_TIME}{NO_PLACE_AFTER})",
        text,
        re.IGNORECASE,
    )
    until_time = re.search(
        rf"\b(?:до|к|по)\s*(?:{TIME_RE}|(?:[01]?\d|2[0-4])\s*(?:час(?:а|ов|ам)?)?{NO_PLACE_AFTER}|полуночи|утра|вечера)\b",
        text,
        re.IGNORECASE,
    )
    duration = re.search(
        r"(?:(?:от\s*\d+(?:[.,]\d+)?\s*до\s*\d+(?:[.,]\d+)?"
        r"|\d+(?:[.,]\d+)?\s*[-–—]\s*\d+(?:[.,]\d+)?"
        r"|(?:до|на|около|примерно|ориентировочно)?\s*\d+(?:[.,]\d+)?(?:-го)?)\s*"
        r"(?:час(?:а|ов)?|ч\.?|минут[аы]?|мин\.?|сут(?:ок|ки)?)"
        r"|(?:около\s+)?пол(?:у)?часа)\b",
        text,
        re.IGNORECASE,
    )

    parts = []
    if time_range:
        parts.append(time_range.group(0).strip())
    else:
        text_without_until = text
        if until_time:
            text_without_until = text[:until_time.start()] + text[until_time.end():]

        start_match = re.search(
            rf"(?:(?:\b(?:с|в|на|после|около|примерно|ориентировочно)\s*)?{TIME_RE}"
            rf"|\b(?:с|в|на|после|около)\s+(?:[01]?\d|2[0-4])\b(?:\s*час(?:а|ов)?)?{NO_PLACE_AFTER})",
            text_without_until,
            re.IGNORECASE,
        )
        parts.append(start_match.group(0).strip() if start_match else f"пост в {post_time}")
        if until_time:
            parts.append(until_time.group(0).strip())

    if duration:
        dur = duration.group(0).strip()
        if not any(dur in p for p in parts):
            parts.append(dur)

    return " | ".join(parts)


async def fetch_posts(session: aiohttp.ClientSession) -> list[tuple[str, str, str, str]]:
    url = f"https://t.me/s/{CHANNEL_USERNAME}"
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    params = {"_": str(int(time.time()))}
    async with session.get(url, headers=headers, params=params) as resp:
        resp.raise_for_status()
        html = await resp.text()

    soup = BeautifulSoup(html, "html.parser")
    posts = []
    for msg in soup.select("div.tgme_widget_message"):
        post_id = msg.get("data-post")
        if not post_id:
            continue

        post_time = "??:??"
        time_tag = msg.select_one("a.tgme_widget_message_date time")
        if time_tag and time_tag.get("datetime"):
            try:
                dt = datetime.fromisoformat(time_tag["datetime"].replace("Z", "+00:00"))
                post_time = dt.astimezone(CRIMEA_TZ).strftime("%H:%M")
            except ValueError:
                pass

        main_text = ""
        reply_text = ""
        for block in msg.select("div.tgme_widget_message_text"):
            if block.find_parent("a", class_="tgme_widget_message_reply"):
                reply_text = block.get_text("\n", strip=True)
            else:
                main_text = block.get_text("\n", strip=True)

        if main_text:
            posts.append((post_id, post_time, main_text, reply_text))

    return posts


async def monitor_channel(bot: Bot, seen_posts: dict[str, str], state: dict):
    timeout = aiohttp.ClientTimeout(total=12)
    initialized = False
    error_streak = 0

    while True:
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                while True:
                    try:
                        posts = await fetch_posts(session)
                        error_streak = 0

                        if not initialized:
                            for post_id, _, main_text, _ in posts:
                                seen_posts[post_id] = main_text
                            initialized = True
                            logging.info("Бот запущен. Отслеживается канал @%s", CHANNEL_USERNAME)
                        else:
                            for post_id, post_time, main_text, reply_text in posts:
                                is_edited = post_id in seen_posts and seen_posts[post_id] != main_text
                                if post_id in seen_posts and not is_edited:
                                    continue

                                norm_main = normalize_text(main_text)
                                norm_full = normalize_text(f"{main_text}\n{reply_text}".strip())
                                target = detect_target(norm_main, norm_full)
                                logging.info("Пост %s | совпадение: %s", post_id, target)

                                if target:
                                    status = detect_status(main_text)
                                    if is_edited:
                                        status = f"✏️ {status} (обновлено)"
                                    time_line = format_time_line(main_text, post_time)
                                    alert = f"{status} ({target})\n🕒 {time_line}"
                                    await bot.send_message(chat_id=ADMIN_ID, text=alert)
                                    state["last_alert"] = alert
                                    save_last_alert(alert)

                                seen_posts[post_id] = main_text
                                while len(seen_posts) > 200:
                                    seen_posts.pop(next(iter(seen_posts)))
                    except aiohttp.ClientResponseError as e:
                        error_streak += 1
                        logging.warning("HTTP ошибка %s (%s). Повтор...", e.status, e.message)
                        if e.status == 429:
                            await asyncio.sleep(60)
                    except Exception as e:
                        error_streak += 1
                        logging.error("Ошибка при проверке канала: %s", e)

                    if error_streak >= 3:
                        logging.warning("Пересоздание HTTP-сессии после %d ошибок...", error_streak)
                        error_streak = 0
                        break

                    await asyncio.sleep(CHECK_INTERVAL)
        except Exception as e:
            logging.error("Критическая ошибка сессии: %s", e)

        await asyncio.sleep(CHECK_INTERVAL)


async def main():
    logging.basicConfig(level=logging.INFO)
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    seen_posts: dict[str, str] = {}
    state = {"last_alert": load_last_alert()}

    @dp.message(Command("start", "status", "ping"))
    async def cmd_status(message: Message):
        await message.answer(
            f"✅ Работаю!\n"
            f"Канал: @{CHANNEL_USERNAME}\n"
            f"Интервал: {CHECK_INTERVAL} сек.\n"
            f"Отслежено постов: {len(seen_posts)}"
        )

    @dp.message(Command("last"))
    async def cmd_last(message: Message):
        await message.answer(state["last_alert"])

    monitor_task = asyncio.create_task(monitor_channel(bot, seen_posts, state))
    try:
        await dp.start_polling(bot)
    finally:
        monitor_task.cancel()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())