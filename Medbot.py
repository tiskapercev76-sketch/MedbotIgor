import asyncio
import aiohttp
import logging
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder
from bs4 import BeautifulSoup
import json
import os
from urllib.parse import urljoin, urlparse, urlsplit
from openai import OpenAI
import colorama
from colorama import Fore, Style
from aiogram import F
import re
import requests
from playwright.async_api import async_playwright
import feedparser
from bs4 import BeautifulSoup

from database import (
    init_db,
    save_post,
    get_unread_posts_by_site,
    mark_post_as_read,
    post_exists,
    get_post_by_link,
    get_post_by_id      # ← вот это нужно добавить
)




# ========= НАСТРОЙКИ =========
BOT_TOKEN = os.getenv("BOT_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
SCRAPENINJA_API_KEY = os.getenv("SCRAPENINJA_API_KEY")
GROUP_CHAT_ID = -1003435366682
STOP_FLAGS = {}


if not BOT_TOKEN or not OPENAI_API_KEY:
    raise RuntimeError("Установи переменные окружения BOT_TOKEN и OPENAI_API_KEY")

# --- Инициализация бота и OpenAI ---
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
client = OpenAI(api_key=OPENAI_API_KEY)

# --- Цветной вывод + логирование в файл ---
colorama.init(autoreset=True)
LOG_FILE = "medbot.log"
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler()
    ]
)

SENT_FILE = "sent_articles.json"

PER_ARTICLE_SLEEP = 10
PER_SITE_SLEEP = 3
REQUEST_TIMEOUT = 30
MAX_ARTICLES_PER_SITE = None
RATE_RETRY_DELAY = 30
BASE_VED_URL = "https://www.vedomosti.ru/health"
RBC_SEARCH_URL = "https://www.rbc.ru/search/?query=медицина"


# ---- вспомогательные функции ----
BLACKLIST_PATH_PARTS = (
    "login", "signin", "signup", "register", "auth", "cabinet", "lk", "profile",
    "account", "cart", "basket", "order", "payment", "search", "subscribe",
    "subscription", "settings", "privacy", "terms", "help", "support", "contact",
    "tel:", "mailto:", "javascript:", "cdn-cgi", "logout" ,   "войти", "вход", "выйти", "регистрация", "зарегистрироваться",
    "личный кабинет", "кабинет", "профиль", "мой профиль",
    "записаться", "подписаться", "корзина", "оплата", "контакты",
    "поиск", "support", "обратная связь", "поддержка", "subscribe",
    "feedback", "account", "login", "sign in", "sign up"
)

# паттерны, которые с большой вероятностью означают страницу-новость/поста
ARTICLE_PATH_HINTS = (
    "news", "article", "articles", "post", "posts", "press", "story", "stories",
    "journal", "publications", "publication", "media", "blog", "novosti"
)

# короткие анкер-тексты и бесполезные (меню/категории)
SHORT_TEXT_MIN = 12

# ========= САЙТЫ =========
MEDICAL_SITES = [
    "https://remedium.ru/news/",
    "https://medvestnik.ru",
    "https://iz.ru/tag/meditcina",
    "https://minzdrav.gov.ru/news.atom",
    "https://cr.minzdrav.gov.ru/",
    "https://vademec.ru/news/",
    "https://www.vshouz.ru/journal/",
    "https://www.hwcompany.ru/blogs",
    "https://regulation.gov.ru/",
    "https://www.pharmacogenetics-pharmacogenomics.ru/jour",
    "https://www.vedomosti.ru/health",
    "https://www.rbc.ru/search/?query=медицина",
]

GENERAL_SITES = [
    "https://rss.garant.ru/hotlaw/federal/",
    "https://rss.garant.ru/hotlaw/moscow/",
    "https://rss.garant.ru/hotlaw/peter/",
    "http://publication.pravo.gov.ru/documents/daily",
    "https://www.bbc.com/russian",
    "https://pdmnews.ru/",
    "https://1prime.ru/",
    "https://ach.gov.ru/",

]

MED_KEYWORDS = [
    "медицина", "врач", "врачи", "медицин", "здоровье", "здоров", "здравоохран",
    "лекарств", "вакцин", "эпидеми", "диагноз", "диагност", "пациент", "клиник",
    "болезн", "симптом", "лечен", "фарма", "ФМБА", "минздрав", "санитар", "эпидем",
    "госпитал", "медсестр", "инфекц", "коронавирус", "грипп", "прививк"
]

LAW_MED_KEYWORDS = [
    "медицин", "здравоохран", "здоровь",
    "фармацевт", "лекарств",
    "санитар", "эпидемиолог",
    "омс", "обязательное медицинское страхование",
    "медицинск", "фмба", "минздрав"
]



# ========= УТИЛИТЫ =========

def is_blacklisted_path(href: str) -> bool:
    """Возвращает True если href содержит явно служебный/не-новостной сегмент."""
    if not href:
        return True
    low = href.lower()
    # избегаем javascript:, mailto:, tel:
    if low.startswith(("javascript:", "mailto:", "tel:")):
        return True
    for part in BLACKLIST_PATH_PARTS:
        if f"/{part}" in low or low.startswith(f"{part}") or f"?{part}=" in low:
            return True
    return False

async def generate_post(title, desc, link):
    prompt = f"""
Ты — телеграм-блогер в медицинской нише.

Сделай из новости полноценный блогерский пост.

Структура:
1) Сдержанная компетентная интонация 
2) Кратко, но в меру выразительно перескажи суть новости
3) Добавь объяснение, почему это важно для людей/пациентов/врачей
4) Добавь эмодзи по смыслу
5) Добавь 5–10 тематических хэштегов (#медицина #здоровье …)
6) В самом конце добавь ссылку на источник: {link}

Новость:
Заголовок: {title}
Описание: {desc[:1500]}
"""

    try:
        resp = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=400,
            temperature=0.9
        )
        return resp.choices[0].message.content.strip()

    except Exception as e:
        logging.error(f"Ошибка generate_post: {e}")
        return "Ошибка генерации поста."


def looks_like_article(href: str, anchor_text: str) -> bool:
    """
    Простая эвристика: если в пути есть подсказки (news/article/post и т.д.)
    или если анкер-длинный и содержит глагол/существительное, значит вероятно статья.
    """
    if not href:
        return False
    parsed = urlsplit(href)
    path = parsed.path.lower()
    # если явно есть подсказки — считаем годной
    for hint in ARTICLE_PATH_HINTS:
        if f"/{hint}" in path or path.endswith(f"-{hint}") or f"/{hint}-" in path:
            return True
    # если путь очень короткий — отвергаем (главная/категория)
    path_segments = [seg for seg in path.split("/") if seg]
    if len(path_segments) < 2:
        # иногда статьи имеют 1 сегмент (например /p12345), но чаще это не статья
        return False
    # анкер текст длиннее порога — потенциально статья
    if anchor_text and len(anchor_text.strip()) >= SHORT_TEXT_MIN:
        return True
    # если есть цифры + читаемый slug — возможно статья
    if re.search(r"/\d{4}/\d{2}/", path) or re.search(r"/\d{5,}", path):
        return True
    return False

import datetime

async def background_parser():
    await asyncio.sleep(5)  # дать боту подняться

    while True:
        logging.info("🔄 Фоновый парсинг новостей...")

        try:
            all_sites = MEDICAL_SITES + GENERAL_SITES
            articles = await get_all_latest_articles(all_sites)

            for art in articles:
                site  = art.get("source")
                title = art.get("title")
                desc  = art.get("desc", "")
                link  = art.get("link")

                if post_exists(link):
                    logging.info(f"⏭ Уже есть в базе, пропускаем: {title}")
                    continue

                comment = await summarize_article(title, desc)

                save_post(
                    site=site,
                    title=title,
                    description=desc,
                    comment=comment,
                    link=link,
                    parsed_at=datetime.datetime.now().isoformat()
                )

                logging.info(f"🆕 Добавлена новая статья: {title}")
                await asyncio.sleep(1)

        except Exception as e:
            logging.error("💥 Ошибка в background_parser:", exc_info=True)

        # 🔐 Даже если всё упало — ждем и продолжаем
        await asyncio.sleep(3 * 60 * 60)  # 3 часа





def normalize_url(base: str, href: str) -> str:
    """Нормализация относительной ссылки в абсолютную и удаление utm-параметров."""
    if not href:
        return ""
    joined = urljoin(base, href)
    # убрать utm-метки и лишние query-параменты (оставим только path+maybe q)
    parsed = urlsplit(joined)
    # сохраняем только схему://netloc/path и, опционально, query если короткий
    cleaned = parsed._replace(query="").geturl()
    return cleaned

def encode_site_name(site: str) -> str:
    return site.replace(".", "_").replace("-", "_")

def contains_medical_keywords(text: str) -> bool:
    if not text:
        return False
    text = text.lower()
    return any(kw in text for kw in MED_KEYWORDS)

def load_sent_articles():
    if not os.path.exists(SENT_FILE):
        return set()
    try:
        with open(SENT_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    except Exception as e:
        logging.warning(f"Ошибка при чтении {SENT_FILE}: {e}")
        return set()

def save_sent_articles(sent_links):
    tmp = SENT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(list(sent_links), f, ensure_ascii=False, indent=2)
    os.replace(tmp, SENT_FILE)

def has_class(classes, *keywords):
    if not classes:
        return False
    if isinstance(classes, str):
        classes = [classes]
    return any(any(k in c for c in classes) for k in keywords)

# ========= HTTP =========
async def fetch_html(session: aiohttp.ClientSession, url: str):
    headers = {"User-Agent": "Mozilla/5.0 (compatible; MedNewsBot/1.0)"}
    try:
        async with session.get(url, headers=headers, timeout=REQUEST_TIMEOUT) as resp:
            if resp.status != 200:
                logging.warning(f"HTTP {resp.status} при запросе {url}")
                return ""
            return await resp.text()
    except Exception as e:
        logging.error(f"Ошибка запроса {url}: {e}")
        return ""


# ========= Парсеры по сайтам (ручные для ключевых сайтов) ==========

def parse_vshouz(soup: BeautifulSoup, base_url: str, limit=None):
    """
    Высшая школа организации и управления здравоохранением — журнал и новости.
    Берём только ссылки из раздела /journal/ или /news/
    """
    allowed_segments = ("/journal/", "/news/")
    anchors = soup.find_all("a", href=True)
    articles = []

    for a in anchors:
        href = a.get("href", "").strip()
        text = a.get_text(" ", strip=True)
        if not href or not text or len(text) < 12:
            continue
        # оставляем только подходящие разделы
        if not any(seg in href for seg in allowed_segments):
            continue

        link = urljoin(base_url, href)
        title = text.strip()
        desc_tag = a.find_next("p")
        desc = desc_tag.get_text(strip=True) if desc_tag else ""

        articles.append({
            "title": title,
            "desc": desc,
            "date": "",
            "link": link,
            "source": "vshouz.ru"
        })
        if limit and len(articles) >= limit:
            break

    return articles

async def fetch_rbc_search_html() -> str:
    """
    Загружает страницу поиска РБК по запросу 'медицина' через Playwright,
    чтобы результаты, отрисованные JS, попали в HTML.
    """
    logging.info("🌐 [RBC] Загружаю страницу поиска через Playwright...")
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            page = await browser.new_page()

            await page.goto(RBC_SEARCH_URL, timeout=60000)

            # Небольшая выдержка, чтобы результаты успели прогрузиться
            await page.wait_for_timeout(4000)

            html = await page.content()
            await browser.close()
            return html
    except Exception as e:
        logging.error(f"❌ [RBC] Ошибка Playwright: {e}")
        return ""


def parse_rbc_search(soup: BeautifulSoup, base_url: str, limit=None):
    """
    Парсер страницы поиска РБК.
    Здесь мы НЕ используем свои мед. ключевики, потому что поиск уже по 'медицина'.
    Если верстка поменяется, возможно, придётся поправить селекторы.
    """

    articles = []

    # Вариант 1: старая верстка (search-item)
    items = soup.select("div.search-item.js-search-item")

    # Вариант 2: возможная новая верстка — ссылки с data-qa
    if not items:
        items = [el.parent for el in soup.select("a[data-qa='serp-item_title']")]

    if not items:
        logging.warning("⚠️ RBC: не найдено блоков результатов поиска")
        return []

    logging.info(f"🔍 RBC: найдено элементов поиска: {len(items)}")

    for item in items[:limit] if limit else items:
        # ----- ссылка + заголовок -----
        a = item.select_one("a.search-item__link") or item.select_one("a[data-qa='serp-item_title']")
        if not a:
            continue

        link = a.get("href", "").strip()
        title = a.get_text(strip=True)

        # ----- дата -----
        date_el = (
            item.select_one("span.search-item__date") or
            item.select_one("span[data-qa='serp-item_date']")
        )
        date = date_el.get_text(strip=True) if date_el else ""

        # ----- краткий текст -----
        text_el = item.select_one("div.search-item__text") or item.select_one("div[data-qa='serp-item_description']")
        desc = text_el.get_text(" ", strip=True) if text_el else ""

        if not link or not title:
            continue

        articles.append({
            "title": title,
            "desc": desc,
            "date": date,
            "link": link,
            "source": "rbc.ru"
        })

    logging.info(f"✅ RBC: собрано статей: {len(articles)}")
    return articles

PDM_PAGES = [
    "https://pdmnews.ru/",
    "https://pdmnews.ru/page/2/",
    "https://pdmnews.ru/page/3/",
    "https://pdmnews.ru/page/4/",
    "https://pdmnews.ru/page/5/",
    "https://pdmnews.ru/page/6/",
]


async def fetch_pdm_page(session, url: str) -> str:
    """
    Обычный статический запрос — сайт pdmnews.ru НЕ использует JS,
    поэтому никакой Render/Playwright не нужен.
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; MedNewsBot/1.0)"
    }
    try:
        async with session.get(url, headers=headers, timeout=20) as resp:
            if resp.status != 200:
                logging.warning(f"[PDMnews] HTTP {resp.status} при загрузке {url}")
                return ""
            return await resp.text()
    except Exception as e:
        logging.error(f"[PDMnews] Ошибка загрузки {url}: {e}")
        return ""


def parse_pdm_page_html(html: str) -> list:
    """
    Парсер одного HTML-файла PDMnews.
    Структура проверена по файлу pdm_page4_debug.html.
    """
    soup = BeautifulSoup(html, "html.parser")

    # Каждый блок новости: <div class="ndg-blog-loop">
    blocks = soup.select("div.ndg-blog-loop")
    if not blocks:
        logging.warning("⚠️ PDMnews: не найдено блоков .ndg-blog-loop")
        return []

    articles = []

    for b in blocks:
        # Заголовок
        a = b.select_one("div.ndg-blog-loop-info span a")
        if not a:
            continue

        title = a.get_text(" ", strip=True)
        link = a.get("href", "").strip()

        # Краткое описание
        ex = b.select_one("div.ndg-blog-loop-excerpt p")
        desc = ex.get_text(" ", strip=True) if ex else ""

        # Дата
        date_p = b.select_one("div.ndg-search-blog-meta p")
        date = date_p.get_text(strip=True) if date_p else ""

        articles.append({
            "title": title,
            "desc": desc,
            "date": date,
            "link": link,
            "source": "pdmnews.ru"
        })

    return articles


async def parse_pdmnews():
    """
    Финальный рабочий парсер PDMnews.ru
    — Быстрый
    — Надёжный
    — Собирает страницы 1–6
    — Фильтрует по медицинским ключевикам
    """
    logging.info("📡 Парсинг PDMnews (BeautifulSoup, без JS)")

    gathered = []

    async with aiohttp.ClientSession() as session:
        for idx, url in enumerate(PDM_PAGES):

            html = await fetch_pdm_page(session, url)
            if not html:
                continue

            # сохраняем debug только для первой страницы
            if idx == 0:
                try:
                    with open("debug_pdmnews_final.html", "w", encoding="utf-8") as f:
                        f.write(html)
                except:
                    pass

            page_articles = parse_pdm_page_html(html)
            logging.info(f"🔎 Найдено на странице {url}: {len(page_articles)}")

            # фильтруем по мед. ключевикам
            for art in page_articles:
                if contains_medical_keywords(art["title"] + " " + art["desc"]):
                    gathered.append(art)

    logging.info(f"🟢 PDMnews: итог собрано {len(gathered)} статей")
    return gathered




# === Универсальный парсер для medvestnik.ru ===
def parse_medvestnik(soup, base_url, limit=10):
    articles = []

    items = soup.select("div.item-content.item-content-row")

    for item in items[:limit]:
        link_tag = item.select_one("h5 a")
        if not link_tag:
            continue

        href = link_tag.get("href")
        if href.startswith("/"):
            href = "https://medvestnik.ru" + href

        title = link_tag.text.strip()

        date_tag = item.select_one("div.date")
        date = date_tag.text.strip() if date_tag else ""

        articles.append({
            "title": title,
            "desc": "",
            "date": date,
            "link": href,
            "source": "medvestnik.ru"
        })

    return articles



def parse_remedium(soup, base_url, limit=10):
    """
    Исправленный парсер Remedium.ru
    — ссылки теперь корректные
    — больше нет удвоения /news/news/
    """

    articles = []
    items = soup.select("div.b-section-item")

    for item in items[:limit]:
        title_tag = item.select_one(".b-section-item__title a")
        if not title_tag:
            continue

        title = title_tag.get_text(strip=True)
        href = title_tag.get("href", "").strip()

        if not href:
            continue

        # ✔️ FIX: правильное построение абсолютной ссылки
        if href.startswith("http"):
            link = href
        else:
            link = "https://remedium.ru" + href

        # Описание
        desc_tag = item.select_one(".b-section-item__desc")
        summary = desc_tag.get_text(" ", strip=True) if desc_tag else ""

        # Дата
        date_tag = item.select_one(".b-meta-item span:nth-child(2)")
        date_text = date_tag.get_text(strip=True) if date_tag else ""

        articles.append({
            "title": title,
            "desc": summary,
            "date": date_text,
            "link": link,
            "source": "remedium.ru"
        })

    logging.info(f"🔍 Remedium: собрано статей — {len(articles)}")
    return articles






# === minzdrav.gov.ru/news ===
async def parse_minzdrav_atom(session: aiohttp.ClientSession, limit=None):
    """
    Асинхронный Atom-парсер Минздрава — использует внешнюю aiohttp сессию!
    """
    url = "https://minzdrav.gov.ru/news.atom"

    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; MedBot/1.0)",
        "Accept": "application/atom+xml,application/xml,text/xml"
    }

    try:
        async with session.get(url, headers=headers, timeout=20) as resp:
            if resp.status != 200:
                logging.error(f"Minzdrav Atom HTTP {resp.status}")
                return []
            xml_text = await resp.text()

    except Exception as e:
        logging.error(f"Ошибка загрузки Atom Minzdrav: {e}")
        return []

    # Разбор XML локально
    try:
        feed = feedparser.parse(xml_text)
    except Exception as e:
        logging.error(f"Ошибка feedparser Minzdrav: {e}")
        return []

    articles = []
    for entry in feed.entries[:limit]:
        articles.append({
            "title": entry.get("title", "").strip(),
            "desc": entry.get("summary", "").strip() if "summary" in entry else "",
            "date": entry.get("published", ""),
            "link": entry.get("link", ""),
            "source": "minzdrav.gov.ru"
        })

    logging.info(f"🟢 Minzdrav Atom: {len(articles)} статей")
    return articles





def parse_vademec(soup: BeautifulSoup, base_url: str, limit=None):
    """
    Финальный точный парсер Vademec.ru.
    Работает на реальной вёрстке (anchor-блоки news-block).
    """

    articles = []

    # Все новости — это <a class="news-block ...">
    blocks = soup.select("a.news-block")
    if not blocks:
        logging.warning("⚠️ Vademec: блоки news-block не найдены")
        return []

    for block in blocks[:limit]:

        # Ссылка
        href = block.get("href", "")
        if not href:
            continue

        if href.startswith("/"):
            link = "https://vademec.ru" + href
        else:
            link = href

        # Заголовок
        title_tag = block.select_one("h4.news-block__title")
        title = title_tag.get_text(" ", strip=True) if title_tag else ""

        # Категория
        category_tag = block.select_one("span.news-block__tag a")
        category = category_tag.get_text(strip=True) if category_tag else ""

        # Дата
        date_tag = block.select_one("p.news-block__date")
        date = date_tag.get_text(" ", strip=True) if date_tag else ""

        # Мини-описание можно строить из заголовка
        # или можно оставить пустым — под summary от OpenAI
        desc = ""

        articles.append({
            "title": title,
            "desc": desc,
            "date": date,
            "category": category,
            "link": link,
            "source": "vademec.ru"
        })

    logging.info(f"🔥 Vademec: собрано статей: {len(articles)}")
    return articles





def parse_cr_minzdrav(soup: BeautifulSoup, base_url: str, limit=None):
    # Центр развития — ищем блоки с новостями
    items = soup.find_all("div", class_=lambda c: c and ("item" in c or "news" in c))
    news = []
    for item in items[:limit] if limit else items:
        a = item.find("a", href=True)
        title = a.get_text(strip=True) if a else ""
        desc = (item.find("p").get_text(strip=True) if item.find("p") else "")
        date = (item.find("time").get_text(strip=True) if item.find("time") else "")
        link = urljoin(base_url, a.get("href", "")) if a else ""
        news.append({"title": title, "desc": desc, "date": date, "link": link, "source": "cr.minzdrav.gov.ru"})
    return news

def parse_hwcompany(soup: BeautifulSoup, base_url: str, limit=None):
    """
    Парсер страницы https://www.hwcompany.ru/blogs
    Все материалы там медицинские, поэтому доп. фильтрация по ключевикам не нужна.
    """
    articles = []

    # Каждый блог — это ссылка <a class="t404__link" ...>
    items = soup.select("a.t404__link")

    if not items:
        logging.warning("⚠️ HW Company: не найдено ни одного блока .t404__link")
        return []

    for item in items[:limit] if limit else items:
        href = item.get("href", "").strip()
        if not href:
            continue

        # Превращаем в абсолютный URL
        link = urljoin(base_url, href)

        # Заголовок
        title_tag = item.select_one(".t404__title")
        title = title_tag.get_text(" ", strip=True) if title_tag else ""

        # Краткое описание
        descr_tag = item.select_one(".t404__descr")
        desc = descr_tag.get_text(" ", strip=True) if descr_tag else ""

        if not title:
            continue

        articles.append({
            "title": title,
            "desc": desc,
            "date": "",  # на /blogs даты в карточке нет, можно потом добирать со страницы статьи
            "link": link,
            "source": "hwcompany.ru",
        })

    logging.info(f"🟢 HW Company: найдено статей: {len(articles)}")
    return articles



# === iz.ru (без API, HTML scraping) ===
def parse_iz_ru_html(soup: BeautifulSoup, base_url: str, limit=None):
    """
    Парсер страницы https://iz.ru/tag/meditcina
    Использует реальные блоки, найденные в debug HTML.
    """
    articles = []

    # Каждый материал находится в div.tag-materials-item__box[itemtype="https://schema.org/Article"]
    items = soup.select('div.tag-materials-item__box[itemtype="https://schema.org/Article"]')

    for item in items:
        try:
            link_tag = item.find("a", href=True)
            if not link_tag:
                continue

            link = link_tag["href"]
            if not link.startswith("http"):
                link = "https://iz.ru" + link

            # Заголовок
            title_meta = item.select_one('meta[itemprop="headline"]')
            title = title_meta["content"].strip() if title_meta else ""

            if not title:
                # fallback: <h3><span>Title</span></h3>
                h3 = item.find("h3")
                if h3:
                    span = h3.find("span")
                    if span:
                        title = span.get_text(strip=True)

            # Описание
            desc_tag = item.select_one('[itemprop="description"]')
            desc = desc_tag.get_text(" ", strip=True) if desc_tag else ""

            # Дата
            date_meta = item.select_one('meta[itemprop="datePublished"]')
            date = date_meta["content"] if date_meta else ""

            # Картинка
            img_meta = item.select_one('meta[itemprop="image"]')
            image = img_meta["content"] if img_meta else ""

            articles.append({
                "title": title,
                "desc": desc,
                "date": date,
                "link": link,
                "image": image,
                "source": "iz.ru"
            })

            if limit and len(articles) >= limit:
                break

        except Exception as e:
            logging.error(f"Ошибка парсинга элемента iz.ru: {e}")

    logging.info(f"🔥 iz.ru HTML: собрано {len(articles)} статей")
    return articles



# ========= Fallback generic =========
def parse_generic(soup: BeautifulSoup, base_url: str, limit=None):
    """
    Более строгий generic-парсер: отбрасывает логины/личные кабинеты и т.п.,
    предпочитая ссылки, похожие на статьи. Возвращает кандидатов (title, link, desc).
    """
    parsed_base = urlparse(base_url)
    base_domain = parsed_base.netloc
    anchors = soup.find_all("a", href=True)
    candidates = []

    for a in anchors:
        href = a.get("href").strip()
        text = a.get_text(" ", strip=True)
        # skip anchors that are too short or non-descriptive
        if not text or len(text) < SHORT_TEXT_MIN:
            continue
        # skip javascript/mailto/tel
        if href.startswith(("javascript:", "mailto:", "tel:")):
            continue
        # normalize
        link = normalize_url(base_url, href)
        if not link:
            continue
        # skip different domain external links (we want same-site content)
        p = urlparse(link)
        if base_domain not in p.netloc and p.netloc:
            continue
        # skip blacklisted paths (login, register etc.)
        if is_blacklisted_path(link):
            continue
        # heuristics: accept if looks like article OR anchor text long enough
        if not looks_like_article(link, text):
            continue
        # OK — candidate
        candidates.append({"title": text, "desc": "", "date": "", "link": link, "source": base_domain})
        # optional early stop
        if limit and len(candidates) >= limit:
            break

    # убрать дубликаты по ссылке, сохранить порядок
    seen = set()
    news = []
    for c in candidates:
        if c["link"] in seen:
            continue
        seen.add(c["link"])
        news.append(c)
    return news

import xml.etree.ElementTree as ET
import aiohttp
import logging

import aiohttp
import xml.etree.ElementTree as ET
from urllib.parse import urljoin

PRAVO_RSS_URL = "http://publication.pravo.gov.ru/api/rss?pageSize=200"


async def parse_pravo_rss(limit=200):
    """
    Идеальный парсер для publication.pravo.gov.ru RSS.
    Без feedparser, без BeautifulSoup.
    Абсолютно стабильный.
    """

    logging.info("📡 Парсинг RSS publication.pravo.gov.ru ...")

    # ====== 1. Получаем XML ======
    async with aiohttp.ClientSession() as session:
        async with session.get(PRAVO_RSS_URL, timeout=20) as resp:
            xml_text = await resp.text(errors="ignore")

    if not xml_text.strip():
        logging.warning("⚠️ RSS pravo.gov.ru пустой ответ")
        return []

    # ====== 2. Парсим ElementTree ======
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        logging.error(f"❌ Ошибка XML pravo.gov.ru: {e}")
        return []

    # ====== 3. Ищем channel/item ======
    channel = root.find("channel")
    if channel is None:
        logging.warning("⚠️ Не найден <channel>")
        return []

    items = channel.findall("item")
    logging.info(f"📥 Получено документов из RSS: {len(items)}")

    articles = []

    # ====== 4. Обрабатываем каждый документ ======
    for it in items[:limit]:
        title = it.findtext("title", "").strip()
        desc = it.findtext("description", "").strip()
        link = it.findtext("link", "").strip()

        # фильтрация по мед. ключам
        if not contains_medical_keywords(title + " " + desc):
            continue

        articles.append({
            "title": title,
            "desc": desc,
            "link": link,
            "source": "publication.pravo.gov.ru",
            "date": it.findtext("pubDate", "").strip()
        })

    logging.info(f"🟢 pravo.gov.ru RSS: собрано {len(articles)} статей")
    return articles







# === BBC Russian ===
def parse_bbc(soup, base_url, limit):
    items = soup.find_all("a", href=True)
    articles = []
    for a in items:
        title = a.get_text(strip=True)
        link = a.get("href", "")
        if not title or not link:
            continue
        if not link.startswith("https"):
            link = urljoin(base_url, link)
        if contains_medical_keywords(title):
            articles.append({"title": title, "desc": "", "date": "", "link": link})
    print(f"🔍 BBC Russian: {len(articles)} новостей с мед. ключевиками")
    return articles[:limit]


def parse_regulation(soup: BeautifulSoup, base_url: str, limit=None):
    """
    Парсер для regulation.gov.ru — берёт только материалы из раздела /regulation/materials/
    и фильтрует по медицинским ключевикам.
    """
    anchors = soup.find_all("a", href=True)
    articles = []
    allowed_segment = "/regulation/materials/"

    for a in anchors:
        href = a.get("href", "").strip()
        text = a.get_text(" ", strip=True)

        if not href or not text or len(text) < 12:
            continue

        # Берём только из нужного раздела
        if allowed_segment not in href:
            continue

        # Формируем абсолютную ссылку
        link = urljoin(base_url, href)

        # Фильтруем по мед. ключевикам (в тексте ссылки)
        if not contains_medical_keywords(text):
            continue

        articles.append({
            "title": text,
            "desc": "",
            "date": "",
            "link": link,
            "source": "regulation.gov.ru"
        })

        if limit and len(articles) >= limit:
            break

    logging.info(f"🔍 regulation.gov.ru: найдено {len(articles)} релевантных материалов")
    return articles

# === Ведомости ===
# === Ведомости: раздел /health (через Playwright, рабочий парсер) ===

async def fetch_vedomosti_html() -> str:
    """
    Загружает HTML раздела https://www.vedomosti.ru/health через Playwright.
    """
    logging.info("🌐 [Vedomosti] Загружаю страницу /health через Playwright...")
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            page = await browser.new_page()

            await page.goto(BASE_VED_URL, timeout=60000)
            await page.wait_for_timeout(2000)

            html = await page.content()
            await browser.close()
            return html
    except Exception as e:
        logging.error(f"❌ [Vedomosti] Ошибка Playwright: {e}")
        return ""


def parse_vedomosti_html(html: str, limit=None):
    """
    Новый аккуратный парсер для Ведомостей /health.
    Берёт заголовок ТОЛЬКО из <h2>, а не из текста ссылки!
    """

    if not html:
        logging.warning("⚠️ [Vedomosti] Пустой HTML, нечего парсить")
        return []

    soup = BeautifulSoup(html, "html.parser")
    articles = []

    # --- 1. Карточки новостей ---
    cards = soup.select("div.card, article.card, div.card-article")
    # Ведомости могут менять классы, но core-структура сохраняется

    for card in cards:
        try:
            # Заголовок из <h2>
            h2 = card.find("h2")
            if not h2:
                continue

            a = h2.find("a", href=True)
            if not a:
                continue

            title = a.get_text(strip=True)
            href = a["href"]

            # Полный URL
            if href.startswith("/"):
                link = "https://www.vedomosti.ru" + href
            else:
                link = href

            # Описание
            p = card.find("p")
            summary = p.get_text(" ", strip=True) if p else ""

            # Чистое описание
            desc = summary.replace("|", " | ")

            articles.append({
                "title": title,
                "desc": desc,
                "date": "",
                "link": link,
                "source": "vedomosti.ru"
            })

            if limit and len(articles) >= limit:
                break

        except Exception as e:
            logging.error(f"[Vedomosti] Ошибка парсинга карточки: {e}")

    # ----------------------------------------------------------------------
    # fallback: если карточки не найдены (например старая мобильная версия)
    # ----------------------------------------------------------------------
    if not articles:
        logging.warning("⚠️ [Vedomosti] Переход в fallback режим")
        for a in soup.select("a[href*='/health/']"):
            href = a.get("href")
            text = a.get_text(" ", strip=True)

            if len(text) < 30:
                continue

            link = "https://www.vedomosti.ru" + href if href.startswith("/") else href

            articles.append({
                "title": text[:180].strip(),
                "desc": text,
                "date": "",
                "link": link,
                "source": "vedomosti.ru"
            })
            if limit and len(articles) >= limit:
                break

    logging.info(f"🔥 [Vedomosti] Итог: {len(articles)} статей через карточки + fallback")
    return articles




async def get_vedomosti_articles(limit=None):
    """
    Обёртка: загрузка HTML + парсинг в единый формат.
    """
    html = await fetch_vedomosti_html()
    if not html:
        return []
    return parse_vedomosti_html(html, limit)


# === 1prime.ru ===
def parse_1prime(soup, base_url, limit):
    items = soup.find_all("a", href=True)
    articles = []
    for a in items:
        title = a.get_text(strip=True)
        href = a.get("href")
        if not title or not href:
            continue
        if contains_medical_keywords(title):
            link = urljoin(base_url, href)
            articles.append({"title": title, "desc": "", "date": "", "link": link})
    print(f"🔍 1Prime: {len(articles)} статей по мед. теме")
    return articles[:limit]

# === ach.gov.ru ===
def parse_achgov(soup, base_url, limit):
    items = soup.find_all("a", href=True)
    articles = []
    for a in items:
        title = a.get_text(strip=True)
        href = a.get("href")
        if not title or not href:
            continue
        if contains_medical_keywords(title):
            link = urljoin(base_url, href)
            articles.append({"title": title, "desc": "", "date": "", "link": link})
    print(f"🔍 Аудит. палата: {len(articles)} статей по мед. теме")
    return articles[:limit]

# === garant.ru/news ===
GARANT_RSS_SOURCES = {
    "garant_federal": "https://rss.garant.ru/hotlaw/federal/",
    "garant_moscow": "https://rss.garant.ru/hotlaw/moscow/",
    "garant_peter":  "https://rss.garant.ru/hotlaw/peter/",
}

async def parse_garant_rss(url: str, limit=200):
    logging.info(f"📡 GАРАНТ RSS: парсинг {url}")

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=40) as resp:
                xml_text = await resp.text(errors="ignore")

    except asyncio.TimeoutError:
        logging.error(f"⏳ Таймаут при загрузке {url}")
        return []

    except Exception as e:
        logging.error(f"🚫 Ошибка запроса Garant: {e}")
        return []

    async with aiohttp.ClientSession() as session:
        async with session.get(url, timeout=20) as resp:
            xml_text = await resp.text(errors="ignore")

    if not xml_text.strip():
        logging.warning(f"⚠️ пустой RSS ответ: {url}")
        return []

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        logging.error(f"❌ XML ошибка в {url}: {e}")
        return []

    channel = root.find("channel")
    if channel is None:
        logging.warning("⚠️ Нет <channel> в RSS")
        return []

    items = channel.findall("item")
    logging.info(f"📥 GАРАНТ: получено элементов: {len(items)}")

    result = []

    for it in items[:limit]:
        title = it.findtext("title", "").strip()
        desc = it.findtext("description", "").strip()
        link = it.findtext("link", "").strip()
        date = it.findtext("pubDate", "").strip()

        # фильтр по медицине
        if not contains_medical_keywords(title + " " + desc):
            continue

        result.append({
            "title": title,
            "desc": desc,
            "link": link,
            "date": date,
            "source": "garant.ru"
        })

    logging.info(f"🟢 GАРАНТ RSS: собрано мед. статей: {len(result)}")
    return result



# ========= РАСПРЕДЕЛИТЕЛЬ (для парсеров) =========
async def dispatch_parse(session, soup: BeautifulSoup, base_url: str, limit=None):
    """
    Выбор подходящего парсера по домену и, при необходимости, по пути.
    Больше НЕ используем 'if "rbc.ru" in base_url' — только netloc/path.
    """
    try:
        parsed = urlparse(base_url)
        domain = parsed.netloc.lower().replace("www.", "")
        path = (parsed.path or "/").lower()

        # --- медицинские "основные" сайты ---
        if domain == "medvestnik.ru":
            return parse_medvestnik(soup, base_url, limit)

        elif domain == "remedium.ru":
            return parse_remedium(soup, base_url, limit)


        elif domain == "minzdrav.gov.ru" and path == "/news.atom":

            return await parse_minzdrav_atom(session, limit)

        elif domain == "vademec.ru":

            return parse_vademec(soup, base_url, limit)

        elif domain == "cr.minzdrav.gov.ru":
            return parse_cr_minzdrav(soup, base_url, limit)

        elif domain == "hwcompany.ru":
            return parse_hwcompany(soup, base_url, limit)



        elif domain == "pdmnews.ru":

            return await parse_pdmnews()


        elif domain == "vshouz.ru":
            return parse_vshouz(soup, base_url, limit)

        elif domain == "regulation.gov.ru":
            return parse_regulation(soup, base_url, limit)

        elif domain == "iz.ru" and "/tag/meditcina" in path:
            return parse_iz_ru_html(soup, base_url, limit)

        # --- прочие общие сайты с мед. фильтром по ключевикам ---
        elif domain == "publication.pravo.gov.ru":
            return await parse_pravo_rss(limit)

        elif domain == "bbc.com" and path.startswith("/russian"):
            return parse_bbc(soup, base_url, limit)



        elif domain == "rbc.ru" and path.startswith("/search"):

            return parse_rbc_search(soup, base_url, limit)




        elif domain == "1prime.ru":
            return parse_1prime(soup, base_url, limit)

        elif domain == "ach.gov.ru":
            return parse_achgov(soup, base_url, limit)

        # --- fallback для всех остальных ---
        else:
            return parse_generic(soup, base_url, limit)

    except Exception as e:
        logging.error(f"Ошибка парсинга {base_url}: {e}")
        return []


# ========= Сборщик =========
async def get_all_latest_articles(all_sites, limit_per_site=None):
    results = []

    async with aiohttp.ClientSession() as session:
        for site in all_sites:

            logging.info(f"📡 Парсинг {site}")
            parsed = urlparse(site)
            domain = parsed.netloc.lower()
            path = parsed.path.lower()

            # ================================
            # PDMnews.ru — только наш парсер
            # ================================
            if domain == "pdmnews.ru":
                logging.info("🟢 Используем финальный статический парсер PDMnews")
                articles = await parse_pdmnews()
                results.extend(articles)
                await asyncio.sleep(PER_SITE_SLEEP)
                continue

            # GАРАНТ — три RSS канала
            if site.startswith("https://rss.garant.ru/"):
                logging.info(f"🟢 Используем ГАРАНТ RSS парсер")
                articles = await parse_garant_rss(site, limit_per_site)
                results.extend(articles)
                await asyncio.sleep(PER_SITE_SLEEP)
                continue

            if domain == "publication.pravo.gov.ru":
                logging.info("🟢 Используем RSS парсер publication.pravo.gov.ru")
                articles = await parse_pravo_rss(limit_per_site)
                results.extend(articles)
                await asyncio.sleep(PER_SITE_SLEEP)
                continue

            # ================================
            # 1) Минздрав Atom
            # ================================
            if domain.endswith("minzdrav.gov.ru") and path == "/news.atom":
                logging.info("🟢 Используем Atom-фид Минздрава")
                articles = await parse_minzdrav_atom(session, limit_per_site)
                results.extend(articles)
                await asyncio.sleep(PER_SITE_SLEEP)
                continue

            # ================================
            # 2) RBC: только Playwright
            # ================================
            if domain.endswith("rbc.ru") and path.startswith("/search"):
                logging.info("🌐 [RBC] Используем Playwright")

                html = await fetch_rbc_search_html()
                if not html:
                    logging.warning("⚠️ RBC: пустой HTML")
                    continue

                # DEBUG
                try:
                    with open("debug_rbc_from_bot.html", "w", encoding="utf-8") as f:
                        f.write(html[:500000])
                except:
                    pass

                soup = BeautifulSoup(html, "html.parser")
                site_articles = parse_rbc_search(soup, site, limit_per_site)
                logging.info(f"🔍 RBC вернул: {len(site_articles)} статей")
                results.extend(site_articles)

                await asyncio.sleep(PER_SITE_SLEEP)
                continue

            # ================================
            # 3) Vedomosti /health — строго Playwright
            # ================================
            if domain.endswith("vedomosti.ru") and "/health" in path:
                ved_articles = await get_vedomosti_articles(limit_per_site)
                logging.info(f"🔍 Vedomosti вернул: {len(ved_articles)} статей")
                results.extend(ved_articles)
                await asyncio.sleep(PER_SITE_SLEEP)
                continue

            # ================================
            # 4) Все остальные — загружаем через aiohttp
            # ================================

            html = await fetch_html(session, site)


            if not html:
                logging.warning(f"⚠️ Не удалось получить HTML для {site}")
                continue

            # DEBUG сохранение
            if "vademec.ru/news" in site:
                try:
                    with open("debug_vademec_from_bot.html", "w", encoding="utf-8") as f:
                        f.write(html[:500000])
                except:
                    pass

            if "remedium.ru/news" in site:
                try:
                    with open("debug_remedium.html", "w", encoding="utf-8") as f:
                        f.write(html[:200000])
                except:
                    pass

            if "medvestnik.ru" in site:
                try:
                    with open("debug_medvestnik.html", "w", encoding="utf-8") as f:
                        f.write(html[:200000])
                except:
                    pass

            if "iz.ru/tag/meditcina" in site:
                try:
                    with open("debug_iz_ru.html", "w", encoding="utf-8") as f:
                        f.write(html[:200000])
                except:
                    pass

            # ================================
            # 5) Парсинг через dispatch
            # ================================
            soup = BeautifulSoup(html, "html.parser")
            site_articles = await dispatch_parse(session, soup, site, limit_per_site)

            logging.info(f"🔍 Найдено кандидатов: {len(site_articles)}")
            results.extend(site_articles)

            await asyncio.sleep(PER_SITE_SLEEP)

    return results


# ========= OpenAI summary =========
async def summarize_article(title, text):
    prompt = (
        f"Ты медицинский журналист. Коротко (1–2 предложения) прокомментируй новость.\n\n"
        f"Заголовок: {title}\n\nКраткое содержание (если есть): {text[:500]}\n\nСформулируй связный комментарий в 1–2 предложениях:"
    )
    if not title and not text:
        return "Новость без содержания."
    try:
        resp = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=120,
            temperature=0.7,
        )
        comment = resp.choices[0].message.content.strip()
        if comment.endswith(("...", ",")):
            comment += "."
        logging.info(f"💬 Комментарий создан: {comment[:60]}...")
        return comment
    except Exception as e:
        logging.error(f"Ошибка OpenAI: {e}")
        return "Комментарий временно недоступен."

# ========= Telegram =========

@dp.message(Command("start"))
async def start_cmd(message: types.Message):
    """
    Показывает список сайтов с непрочитанными постами + кнопку 'Отправить всё'.
    """
    rows = get_unread_posts_by_site(site=None, return_grouped=True)

    kb = InlineKeyboardBuilder()

    # если нет новостей
    if not rows:
        kb.button(text="🔄 Отправить ВСЕ статьи", callback_data="send_all")
        kb.adjust(1)
        await message.answer(
            "Пока нет новых новостей.\n"
            "Но ты можешь посмотреть весь архив:",
            reply_markup=kb.as_markup()
        )
        return

    # кнопки по сайтам
    for site, count in rows:
        kb.button(
            text=f"{site} ({count})",
            callback_data=f"send_site_{site}"
        )

    # кнопка отправить всё
    kb.button(text="🔄 Отправить ВСЕ статьи", callback_data="send_all")

    kb.adjust(1)

    await message.answer(
        "<b>Выберите источник новостей:</b>",
        reply_markup=kb.as_markup(),
        parse_mode="HTML"
    )

@dp.callback_query(F.data.startswith("makepost_"))
async def process_makepost(callback: types.CallbackQuery):
    await callback.answer("Готовлю пост...", cache_time=1)

    post_id = int(callback.data.replace("makepost_", ""))
    row = get_post_by_id(post_id)

    if not row:
        await callback.message.answer("❌ Не удалось найти новость в базе.")
        return

    _, site, title, desc, comment, link, parsed_at, read = row

    # генерируем большой пост
    post_text = await generate_post(title, desc, link)

    # отправляем в группу
    try:
        await bot.send_message(
            GROUP_CHAT_ID,
            post_text,
            parse_mode="HTML",
            disable_web_page_preview=False,
        )
        await callback.message.answer("📣 Пост отправлен в канал!")
    except Exception as e:
        logging.error(f"Ошибка отправки в канал: {e}")
        await callback.message.answer("⚠️ Ошибка при отправке в канал.")




@dp.callback_query(F.data.startswith("stop_"))
async def process_stop(callback: types.CallbackQuery):
    """
    Пользователь прервал рассылку.
    Фиксируем STOP_FLAGS[chat_id] = True
    И перерисовываем стартовое меню.
    """

    chat_id = int(callback.data.replace("stop_", ""))

    STOP_FLAGS[chat_id] = True  # ставим флаг остановки

    try:
        await callback.answer("Рассылка остановлена.", cache_time=1)
    except:
        pass

    # Обновляем меню
    await start_cmd(callback.message)




@dp.callback_query(F.data.startswith("send_site_"))
async def process_site_send(callback: types.CallbackQuery):
    """
    Новый быстрый обработчик callback-кнопки:
    — МГНОВЕННО отвечает Telegram (callback.answer)
    — Запускает фоновой таск отправки новостей
    — НЕ блокирует бота
    """

    site = callback.data.replace("send_site_", "")

    # Telegram должен получить callback-ответ в первые ~10 секунд
    try:
        await callback.answer("Загружаю новости...", cache_time=2)
    except Exception:
        pass

    # Запускаем фоновую отправку постов
    asyncio.create_task(send_posts_from_db(callback.message, site))

async def send_all_posts(message: types.Message):
    posts = get_unread_posts_by_site(site=None)

    if not posts:
        await message.answer("Новых статей пока нет.")
        return

    chat_id = message.chat.id
    STOP_FLAGS[chat_id] = False

    await message.answer("📨 Отправляю все свежие новости...")

    for row in posts:

        # STOP
        if STOP_FLAGS.get(chat_id):
            await message.answer("⏹ Рассылка остановлена пользователем.")
            return  # ⚠️ теперь НЕ вызываем start_cmd здесь

        post_id, site, title, desc, comment, link, parsed_at, read = row

        text = (
            f"🩺 <b>{title}</b>\n\n"
            f"{comment}\n\n"
            f"🕒 <i>Спарсено: {parsed_at}</i>\n"
            f"<a href='{link}'>🔗 Источник</a>"
        )

        kb = InlineKeyboardBuilder()
        kb.button(text="📣 Сделать пост для канала", callback_data=f"makepost_{post_id}")
        kb.button(text="⏹ Остановить рассылку", callback_data=f"stop_{chat_id}")
        kb.adjust(1)

        try:
            await message.answer(
                text,
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_markup=kb.as_markup()
            )
        except Exception as e:
            logging.error(f"Ошибка отправки поста: {e}")

        mark_post_as_read(post_id)

        await asyncio.sleep(5)  # ← увеличили до 5 сек






async def send_posts_from_db(message: types.Message, site: str):
    chat_id = message.chat.id
    STOP_FLAGS[chat_id] = False

    posts = get_unread_posts_by_site(site)

    if not posts:
        await message.answer("Нет новых постов для этого сайта.")
        return

    await message.answer(
        f"📨 Публикую свежие новости с сайта <b>{site}</b>…",
        parse_mode="HTML"
    )

    for row in posts:

        # STOP
        if STOP_FLAGS.get(chat_id):
            await message.answer("⏹ Рассылка остановлена пользователем.")
            return  # ⚠️ убрали start_cmd

        post_id, site_name, title, desc, comment, link, parsed_at, read = row

        text = (
            f"🩺 <b>{title}</b>\n\n"
            f"{comment}\n\n"
            f"🕒 <i>Спарсено: {parsed_at}</i>\n"
            f"<a href='{link}'>🔗 Источник</a>"
        )

        kb = InlineKeyboardBuilder()
        kb.button(text="📣 Сделать пост для канала", callback_data=f"makepost_{post_id}")
        kb.button(text="⏹ Остановить рассылку", callback_data=f"stop_{chat_id}")
        kb.adjust(1)

        try:
            await message.answer(
                text,
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_markup=kb.as_markup()
            )
        except Exception as e:
            logging.error(f"Ошибка отправки поста: {e}")

        mark_post_as_read(post_id)

        await asyncio.sleep(5)  # ← увеличили задержку



@dp.callback_query(F.data == "send_all")
async def process_send_all(callback: types.CallbackQuery):
    """
    Отправляет пользователю ВСЕ непрочитанные новости из базы,
    отсортированные по parsed_at (новые сверху).
    """
    try:
        await callback.answer("Готовлю все новости...", cache_time=2)
    except:
        pass

    asyncio.create_task(send_all_posts(callback.message))


# ========= Запуск =========
async def main():
    logging.info(f"{Fore.MAGENTA}🤖 Бот запущен и ждёт команду /start{Style.RESET_ALL}")

    init_db()

    asyncio.create_task(background_parser())
    try:
        await dp.start_polling(bot)
    except Exception as e:
        logging.error(f"Ошибка при запуске бота: {e}")

if __name__ == "__main__":
    asyncio.run(main())