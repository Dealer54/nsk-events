#!/usr/bin/env python3
"""Агент для таксиста: матчи, концерты и массовые события в Новосибирске
на сегодня и завтра -> личное сообщение в Telegram.

Источники: Афиша.ру, Кассы.ру (nsk.kassy.ru), сайт ВК «Локомотив» (домашние
матчи), публичные Telegram-каналы (по желанию), ручной файл manual.json.
Спектакли, детские и прочая «мелочь» отбрасываются.

Режимы (переменная MODE):
  morning - дайджест на сегодня и завтра (по умолчанию)
  evening - только сегодняшний вечер, молчит, если нечего показать
"""
import difflib
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

# ───────────────────────── НАСТРОЙКИ (правь здесь) ─────────────────────────

# Площадки, где событие даёт ВЫСОКИЙ спрос (подстрока, строчными буквами;
# дефисы с пробелами вокруг при сравнении схлопываются: «Сибирь - Арена» = «сибирь-арена»)
HIGH_VENUES = [
    "сибирь-арена", "сибирь арена", "ледовый дворец", "экспоцентр",
    "центральный стадион", "спартак",
]
# Площадки со СРЕДНИМ спросом
# (Мелкие залы вроде филармонии, ДК Горького, ДК Октябрьской революции убраны: их можно вернуть сюда.)
MEDIUM_VENUES = [
    "железнодорожников", "центральный парк", "площадь ленина",
    "локомотив-арена", "маяковского",
]
# Публичные Telegram-каналы с афишей города (имя без @). Пусто = не используем.
TG_CHANNELS = []

# Слова в названии, по которым событие выбрасываем
EXCLUDE = ["мастер-класс", "лекци", "экскурси", "выставк", "кинопоказ",
           "воркшоп", "квиз", "спектакл", "конкурс", "детск", "школ", "студи",
           "отчётн", "отчетн", "иммерсион"]
# Разделы Афиши (первая часть ссылки), которые не берём
SKIP_SECTIONS = {"exhibition", "excursion", "movie", "cinema", "museum",
                 "performance", "musical", "kids"}
# Подсказка типа события по разделу Афиши
SECTION_KIND = {"concert": "концерт", "standup": "шоу", "sport": "матч",
                "sports": "матч", "festival": "праздник"}
# Разделы Кассы.ру, которые берём (остальное - театр, детские, музеи... - мимо)
KASSY_CATS = {"koncerty-i-shou": "концерт", "sport": "матч", "filarmoniya": "концерт"}

# Тип события: (название, ключевые слова)
KINDS = [
    ("хоккей", ["хоккей", "кхл", "хк сибирь", "хк «сибирь»"]),
    ("футбол", ["футбол"]),
    ("баскетбол", ["баскетбол"]),
    ("матч", ["матч", "волейбол", "гандбол", "регби", "турнир", "кубок",
              "чемпионат", "бокс", "мма", "единоборств"]),
    ("концерт", ["концерт", "гастроли", "оркестр", "выступление", "тур "]),
    ("шоу", ["шоу", "представление", "цирк", "стендап", "стенд-ап"]),
    ("праздник", ["фестиваль", "ярмарка", "праздник", "масленица", "салют",
                  "день города", "ёлк", "елк", "новогодн"]),
    ("выставка", ["выставк", "форум", "конгресс"]),
]
# Примерная длительность в минутах (для оценки времени разъезда)
DURATION = {"хоккей": 150, "футбол": 120, "баскетбол": 120, "матч": 120,
            "концерт": 130, "шоу": 120, "праздник": 180, "выставка": 480, "событие": 120}
EMOJI = {"хоккей": "🏒", "футбол": "⚽", "баскетбол": "🏀", "матч": "🏆",
         "концерт": "🎤", "шоу": "🎭", "праздник": "🎉", "выставка": "🏛️", "событие": "📍"}
EXIT_WINDOW_MIN = 60  # сколько минут после конца события считаем «разъездом»

# Адреса площадок: часть названия строчными буквами (дефисы без пробелов) -> адрес.
# Здесь только те, что я нашёл в открытых источниках; остальные допиши сам
# (например: "локомотив-арена": "ул. ..., 00"). Для площадок без адреса даётся ссылка «на карте».
VENUE_ADDRESS = {
    "сибирь-арена": "ул. Немировича-Данченко, 148",
    "сибирь арена": "ул. Немировича-Данченко, 148",
    "ледовый дворец": "ул. Богдана Хмельницкого, 23",   # старый ЛДС «Сибирь»
    "экспоцентр": "ул. Станционная, 104",
}

# Названия соперников волейбольного «Локомотива» по имени картинки на сайте клуба
LOKO_OPP = {
    "belogore": "Белогорье", "dinamo": "Динамо", "zenit": "Зенит (СПб)",
    "zenit-kazan": "Зенит-Казань", "kuzbass": "Кузбасс", "nova": "Нова",
    "dinamo-lo": "Динамо-ЛО", "iaroslavich": "Ярославич", "gorkii": "Горький",
    "fakel-iamal": "Факел Ямал", "gazprom-iugra": "Газпром-Югра",
    "dinamo-ural": "Динамо-Урал", "orenburzhe": "Оренбуржье", "mgtu": "МГТУ",
}

# ──────────────────────────────── ТЕХНИЧЕСКОЕ ───────────────────────────────

NSK = timezone(timedelta(hours=7))  # Новосибирск, без перехода на летнее время
TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")
MODE = os.environ.get("MODE", "morning")
DRY_RUN = os.environ.get("DRY_RUN") == "1"
MANUAL_RUN = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "ru-RU,ru;q=0.9",
}
TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
DIAG = []  # строки диагностики по страницам источников

MON = "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
MONTHS = {m: i + 1 for i, m in enumerate(MON.split("|"))}
MONTH_SLUG = ["yanvarya", "fevralya", "marta", "aprelya", "maya", "iyunya",
              "iyulya", "avgusta", "sentyabrya", "oktyabrya", "noyabrya", "dekabrya"]


def mk(src, title, place, start, end=None, url="", text="",
       time_known=True, level=None, hint=None, address=""):
    return {"src": src, "title": (title or "").strip(), "place": (place or "").strip(),
            "start": start, "end": end, "url": url or "", "text": text or "",
            "time_known": time_known, "level": level, "hint": hint, "address": address or ""}


def flatten(html_text, sep="\n", imgs=False):
    """HTML -> текст, где каждая ссылка превращена в [текст](адрес).
    imgs=True: картинки с alt превращаются в §alt§."""
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    if imgs:
        for img in list(soup.find_all("img", alt=True)):
            try:
                img.replace_with(f"§{img['alt']}§")
            except ValueError:
                continue
    for a in list(soup.find_all("a", href=True)):
        label = a.get_text(" ", strip=True).replace("\n", " ")
        try:
            a.replace_with(f"[{label}]({a['href']})")
        except ValueError:
            continue
    return soup.get_text(sep, strip=True)


def make_dt(day, mon_name, year, hh, mm, day0):
    """Дата из кусочков; без года - ближайший подходящий. None, если дата кривая."""
    try:
        y = int(year) if year else day0.year
        start = datetime(y, MONTHS[mon_name], int(day), hh, mm, tzinfo=NSK)
        if not year and start < day0 - timedelta(days=60):
            start = start.replace(year=y + 1)
        return start
    except (ValueError, KeyError):
        return None


def fetch_pages(label, urls, parse, day0, win_end, need_cards=True, hint=None):
    """Скачивает страницы, разбирает parse(html, day0) -> (события, карточек, всего)."""
    out, ok_pages, matched_total, hinted = [], 0, 0, False
    for i, url in enumerate(urls):
        if i:
            time.sleep(1)
        path = re.sub(r"^https?://[^/]+", "", url) or "/"
        try:
            r = requests.get(url, headers=UA, timeout=30)
        except requests.RequestException as ex:
            DIAG.append(f"{label} {path}: нет соединения ({type(ex).__name__})")
            continue
        if r.status_code != 200:
            DIAG.append(f"{label} {path}: HTTP {r.status_code}")
            continue
        ok_pages += 1
        evs, matched, total = parse(r.text, day0, url)
        matched_total += matched
        if matched == 0 and hint and not hinted:  # покажем, что реально лежит на странице
            idx = r.text.find(hint)
            if idx >= 0:
                hinted = True
                DIAG.append("  ↳ фрагмент страницы: " +
                            re.sub(r"\s+", " ", r.text[max(0, idx - 150):idx + 750]))
        in_win = [e for e in evs if day0 <= e["start"] < win_end]
        out += in_win
        DIAG.append(f"{label} {path}: карточек {matched}" +
                    (f" (всего на сайте {total})" if total else "") +
                    f", в окне {len(in_win)}")
    if ok_pages == 0:
        raise RuntimeError(f"{label}: ни одна страница не открылась")
    if need_cards and matched_total == 0:
        raise RuntimeError(f"{label}: страницы открылись, но карточек событий не найдено "
                           "(формат сайта мог измениться)")
    return out


# ───────────────────────────────── АФИША.РУ ────────────────────────────────

def path_of(href):
    """Адрес без домена, параметров и якоря: '/concert/x-1/'."""
    return re.sub(r"^https?://[^/]+", "", href).split("?")[0].split("#")[0]


EVENT_PATH = re.compile(r"^/(?!novosibirsk/)([a-z_\-]+)/[a-z0-9_\-]+-\d+/?$")  # /concert/nazvanie-123/
VENUE_PATH = re.compile(r"^/novosibirsk/[a-z_\-]+/[a-z0-9_\-]+-\d+/?$")       # /novosibirsk/sportbuilding/arena-55/
PRICE_RE = re.compile(r"₽|^от\s|^билет", re.I)
WHEN_RE = re.compile(
    r"(?P<days>\d{1,2}(?:\s*(?:,|и)\s*\d{1,2})*)\s+(?P<mon>" + MON + r")"
    r"(?:\s+(?P<year>\d{4}))?(?:\s+в\s+(?P<hh>\d{1,2}):(?P<mm>\d{2}))?")


def afisha_urls(day0):
    base = "https://www.afisha.ru/novosibirsk/events/"
    urls = []
    for i in (0, 1):
        d = day0 + timedelta(days=i)
        slug = f"{d.day:02d}-{MONTH_SLUG[d.month - 1]}"
        urls += [f"{base}{slug}/concerts/", f"{base}{slug}/"]
    urls.append("https://www.afisha.ru/novosibirsk/sports/")
    return urls


def page_day_of(url, day0):
    """Для адреса вида /events/28-noyabrya/ вернуть эту дату, иначе None."""
    m = re.search(r"/events/(\d{2})-([a-z]+)/", url)
    if not m or m.group(2) not in MONTH_SLUG:
        return None
    return make_dt(m.group(1), MON.split("|")[MONTH_SLUG.index(m.group(2))], None, 12, 0, day0)


def parse_when(text, day0):
    """Первая дата вида '27 ноября в 20:00' -> [(datetime, время_известно)].
    Диапазоны 'до 27 декабря' пропускаем."""
    low = text.lower()
    for m in WHEN_RE.finditer(low):
        if re.search(r"до\s*$", low[max(0, m.start() - 4):m.start()]):
            continue
        hh = int(m["hh"]) if m["hh"] else None
        res = []
        for d in re.findall(r"\d{1,2}", m["days"]):
            start = make_dt(d, m["mon"], m["year"], hh if hh is not None else 12,
                            int(m["mm"]) if m["mm"] else 0, day0)
            if start:
                res.append((start, hh is not None))
        if res:
            return res
    return []


def parse_afisha(html_text, day0, url=""):
    """Ищем ссылки на площадки; от каждой поднимаемся к карточке, где есть ссылка на событие."""
    soup = BeautifulSoup(html_text, "html.parser")
    page_day = page_day_of(url, day0)
    tm = re.search(r"Показать еще\s+\d+\s+из\s+(\d+)", soup.get_text(" ", strip=True))
    total = int(tm.group(1)) if tm else None
    events, matched, seen = [], 0, set()
    for va in soup.find_all("a", href=True):
        venue = va.get_text(" ", strip=True)
        if not venue or not VENUE_PATH.match(path_of(va["href"])):
            continue
        card, title_a = va.parent, None
        for _ in range(7):
            if card is None:
                break
            for a in card.find_all("a", href=True):
                label = a.get_text(" ", strip=True)
                if label and not PRICE_RE.search(label) and EVENT_PATH.match(path_of(a["href"])):
                    title_a = a
                    break
            if title_a:
                break
            card = card.parent
        if not title_a:
            continue
        href = title_a["href"]
        key = (path_of(href), venue, card.get_text(" ", strip=True)[:200])
        if key in seen:
            continue
        seen.add(key)
        matched += 1
        section = EVENT_PATH.match(path_of(href)).group(1)
        if section in SKIP_SECTIONS:
            continue
        url = href if href.startswith("http") else "https://www.afisha.ru" + path_of(href)
        ctext = card.get_text(" ", strip=True)
        whens = parse_when(ctext, day0)
        if not whens and page_day:  # на странице дня могут писать только «в 20:00»
            low = ctext.lower()
            tm2 = re.search(r"\bв\s+(\d{1,2}):(\d{2})\b", low)
            if tm2 and not re.search(r"до\s+\d{1,2}\s+(?:" + MON + ")", low):
                whens = [(page_day.replace(hour=int(tm2[1]), minute=int(tm2[2])), True)]
        for start, known in whens:
            events.append(mk("Афиша.ру", title_a.get_text(" ", strip=True), venue, start, None,
                             url, "", time_known=known, hint=SECTION_KIND.get(section)))
    return events, matched, total


def fetch_afisha(day0, win_end):
    return fetch_pages("Афиша", afisha_urls(day0), parse_afisha, day0, win_end,
                       hint="/concert/")


# ───────────────────────────────── КАССЫ.РУ ────────────────────────────────

KASSY_EVENT_PATH = re.compile(r"^/events/([a-z0-9\-]+)/\d+-\d+/?$")      # /events/koncerty-i-shou/3-71802409/
KASSY_VENUE_PATH = re.compile(r"^/venue/[a-z0-9\-]+-\d+/?$")             # /venue/lokomotiv-arena-205/ (без зала)
KASSY_DATE_RE = re.compile(r"(\d{1,2})\s+(" + MON + r")\s+(\d{4})\s+(\d{1,2}):(\d{2})")


def parse_kassy(html_text, day0, url=""):
    """Ищем ссылки на события; от каждой поднимаемся к карточке, где есть площадка и дата."""
    soup = BeautifulSoup(html_text, "html.parser")
    events, matched, seen = [], 0, set()
    for ta in soup.find_all("a", href=True):
        m = KASSY_EVENT_PATH.match(path_of(ta["href"]))
        title = ta.get_text(" ", strip=True)
        if not m or not title or title.lower() == "купить":
            continue
        card, va, dm = ta.parent, None, None
        for _ in range(7):
            if card is None:
                break
            va = next((a for a in card.find_all("a", href=True)
                       if a.get_text(strip=True) and KASSY_VENUE_PATH.match(path_of(a["href"]))), None)
            dm = KASSY_DATE_RE.search(card.get_text(" ", strip=True))
            if va and dm:
                break
            card = card.parent
        if not (va and dm):
            continue
        key = (path_of(ta["href"]), dm.group(0))
        if key in seen:
            continue
        seen.add(key)
        matched += 1
        hint = KASSY_CATS.get(m.group(1))
        if not hint:
            continue
        start = make_dt(dm.group(1), dm.group(2), dm.group(3), int(dm.group(4)), int(dm.group(5)), day0)
        if start:
            events.append(mk("Кассы.ру", title, va.get_text(" ", strip=True), start, None,
                             "https://nsk.kassy.ru" + path_of(ta["href"]), "", hint=hint))
    return events, matched, None


def fetch_kassy(day0, win_end):
    base = "https://nsk.kassy.ru"
    return fetch_pages("Кассы", [f"{base}/", f"{base}/events/range-today/",
                                 f"{base}/events/sport/"],
                       parse_kassy, day0, win_end, hint="/venue/")


# ────────────────────── ВОЛЕЙБОЛЬНЫЙ «ЛОКОМОТИВ» (сайт клуба) ──────────────────

# Блок «Календарь игр»: город / турнир / «29 ноября 2026» / «19:00»
LOKO_RE = re.compile(
    r"(?m)^(?P<city>[^\n§\[]+)\n(?P<tour>(?:Чемпионат|Кубок|Суперкубок|Спартакиада|Лига)[^\n]*)\n"
    r"(?P<day>\d{1,2})\s+(?P<mon>" + MON + r")\s+(?P<year>\d{4})"
    r"(?:\n(?P<hh>\d{1,2}):(?P<mm>\d{2}))?$")


def parse_loko(html_text, day0, url=""):
    text = flatten(html_text, imgs=True)
    if "Календарь игр" not in text:
        raise RuntimeError("Локомотив: на странице нет блока «Календарь игр» (формат мог измениться)")
    events, matched, prev_end = [], 0, 0
    for m in LOKO_RE.finditer(text):
        matched += 1
        segment = text[prev_end:m.start()]
        prev_end = m.end()
        if m["city"].strip() != "Новосибирск":
            continue  # выезд
        slugs = [s for s in re.findall(r"§([a-z0-9\-]+)§", segment) if s != "lokomotiv"]
        opp = LOKO_OPP.get(slugs[-1], slugs[-1]) if slugs else "соперник"
        hh = int(m["hh"]) if m["hh"] else None
        start = make_dt(m["day"], m["mon"], m["year"], hh if hh is not None else 12,
                        int(m["mm"]) if m["mm"] else 0, day0)
        if start:
            events.append(mk("Локомотив", f"Волейбол: Локомотив — {opp}", "Локомотив-Арена",
                             start, None, "https://www.lokovolley.com/", m["tour"],
                             time_known=hh is not None, hint="матч"))
    return events, matched, None


def fetch_loko(day0, win_end):
    return fetch_pages("Локомотив", ["https://www.lokovolley.com/"], parse_loko,
                       day0, win_end, need_cards=False)


# ─────────────────────────── ЭКСПОЦЕНТР (novosibexpo.ru) ──────────────────────

EXPO_BASE = "https://www.novosibexpo.ru"
EXPO_SKIP = ("/category/", "/archive", "/index", "/events.html", "/registration", "/visitors/")
EXPO_RANGE_NUM = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})\s*[-–—]\s*(\d{1,2})\.(\d{1,2})\.(\d{4})")
EXPO_NUM = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
EXPO_RU = re.compile(r"(\d{1,2})(?:\s*[-–—]\s*(\d{1,2}))?\s+(" + MON + r")(?:\s+(\d{4}))?")


def expo_range(text, day0):
    """Даты события в тексте карточки -> (первый день, последний день, найденный текст) или None."""
    try:
        m = EXPO_RANGE_NUM.search(text)
        if m:
            return (datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=NSK),
                    datetime(int(m[6]), int(m[5]), int(m[4]), tzinfo=NSK), m.group(0))
        m = EXPO_NUM.search(text)
        if m:
            a = datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=NSK)
            return a, a, m.group(0)
        m = EXPO_RU.search(text.lower())
        if m:
            a = make_dt(m[1], m[3], m[4], 10, 0, day0)
            b = make_dt(m[2] or m[1], m[3], m[4], 10, 0, day0)
            if a and b:
                return a, b, m.group(0)
    except ValueError:
        pass
    return None


def expo_event_link(a):
    """(адрес, название), если ссылка похожа на карточку события Экспоцентра, иначе None."""
    p = path_of(a["href"])
    title = a.get_text(" ", strip=True)
    if (p.startswith("/calendar/") and p.endswith(".html") and len(title) >= 8
            and not any(s in p for s in EXPO_SKIP)):
        return p, title
    return None


def parse_expo(html_text, day0, url=""):
    """Ссылки вида /calendar/....html -> события; даты ищем в тексте карточки."""
    soup = BeautifulSoup(html_text, "html.parser")
    hint = "концерт" if "koncerti" in url else "выставка"
    events, matched, seen, samples = [], 0, set(), []
    for a in soup.find_all("a", href=True):
        link = expo_event_link(a)
        if not link or link[0] in seen:
            continue
        p, title = link
        seen.add(p)
        card, rng = a.parent, None
        for _ in range(4):
            if card is None:
                break
            neighbours = {l[0] for x in card.find_all("a", href=True) if (l := expo_event_link(x))}
            if len(neighbours) > 1:  # захватили соседние карточки - чужую дату не берём
                break
            rng = expo_range(card.get_text(" ", strip=True), day0)
            if rng:
                break
            card = card.parent
        matched += 1
        if len(samples) < 6:
            samples.append(f"{title[:40]} | {rng[2] if rng else 'дата не найдена'}")
        if not rng:
            continue
        d1, d2 = rng[0].date(), rng[1].date()
        if d2 < d1 or (d2 - d1).days > 14:
            d2 = d1
        d = d1
        while d <= d2:
            start = datetime(d.year, d.month, d.day, 10, 0, tzinfo=NSK)
            if day0 <= start < day0 + timedelta(days=2):
                events.append(mk("Экспоцентр", title, "Новосибирск Экспоцентр", start, None,
                                 EXPO_BASE + p, "", time_known=False, level="medium", hint=hint))
            d += timedelta(days=1)
    if MANUAL_RUN:
        DIAG.append(f"Экспоцентр {path_of(url)} - примеры: " + ("; ".join(samples) or "ссылок на события не нашёл"))
        if matched == 0:
            DIAG.append("  ↳ текст страницы: " + soup.get_text(" | ", strip=True)[:500])
    return events, matched, None


def fetch_expo(day0, win_end):
    return fetch_pages("Экспоцентр", [f"{EXPO_BASE}/calendar/events.html",
                                      f"{EXPO_BASE}/calendar/category/koncerti_i_show.html"],
                       parse_expo, day0, win_end, need_cards=False)


# ─────────────────────────────── ХК «СИБИРЬ» (hcsibir.ru) ───────────────────────

# Команды КХЛ (как они подписаны на сайте клуба); длинные названия раньше коротких
HC_TEAMS = ["Металлург Мг", "Салават Юлаев", "Динамо Мн", "Динамо М", "Ак Барс", "ХК Сочи",
            "Северсталь", "Автомобилист", "Нефтехимик", "Авангард", "Адмирал", "Драконы",
            "Локомотив", "Спартак", "Торпедо", "Трактор", "Барыс", "ЦСКА", "Амур", "Лада", "СКА"]
# Карточка будущего домашнего матча на главной в «плоском» тексте:
# «Новосибирск, «Сибирь-Арена» Сибирь Новосибирск 30 ноября 30 НОЯ 19:30 ... Металлург Мг Магнитогорск»
HC_RE = re.compile(
    r"Новосибирск,\s*«Сибирь-Арена»\s+Сибирь\s+Новосибирск\s+(\d{1,2})\s+(" + MON + r")"
    r"\s+\d{1,2}\s+[А-ЯЁ]{3}\s+(\d{1,2}):(\d{2})(.{0,600}?)(?=Купить билет|\[\]\((?:https?://hcsibir\.ru)?/championship/|Новосибирск,\s*«|$)",
    re.S)


def parse_hc(html_text, day0, url=""):
    text = flatten(html_text, sep=" ")
    events, matched = [], 0
    for m in HC_RE.finditer(text):
        matched += 1
        rest = re.sub(r"\[[^\]]*\]\([^)]*\)", " ", m.group(5))
        found = [(rest.find(t), -len(t), t) for t in HC_TEAMS if t in rest]
        opp = min(found)[2] if found else "соперник"
        start = make_dt(m.group(1), m.group(2), None, int(m.group(3)), int(m.group(4)), day0)
        if start:
            events.append(mk("ХК Сибирь", f"Хоккей КХЛ: Сибирь — {opp}", "Сибирь-Арена", start,
                             None, "https://hcsibir.ru/tickets/", "", hint="хоккей"))
    if MANUAL_RUN:
        DIAG.append("ХК Сибирь, ближайшие домашние матчи на главной: " + (
            "; ".join(f"{e['start']:%d.%m %H:%M} {e['title'].replace('Хоккей КХЛ: ', '')}" for e in events) or "не нашёл"))
    return events, matched, None


def fetch_hc(day0, win_end):
    return fetch_pages("ХК Сибирь", ["https://hcsibir.ru/"], parse_hc, day0, win_end,
                       need_cards=False, hint="Сибирь-Арена")


# ──────────────────────────── ДРУГИЕ ИСТОЧНИКИ ─────────────────────────────

def fetch_tg(day0):
    if not TG_CHANNELS:
        return []
    out = []
    for ch in TG_CHANNELS:
        r = requests.get(f"https://t.me/s/{ch}", headers=UA, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"t.me/s/{ch}: HTTP {r.status_code}")
        soup = BeautifulSoup(r.text, "html.parser")
        for m in soup.select("div.tgme_widget_message"):
            body = m.select_one(".tgme_widget_message_text")
            post = m.get("data-post")
            if not body or not post:
                continue
            text = body.get_text(" ", strip=True)
            low = text.lower()
            for i, word in ((0, "сегодня"), (1, "завтра")):
                day = day0 + timedelta(days=i)
                if day.strftime("%d.%m") in low or word in low:
                    tm = TIME_RE.search(text)
                    start = day.replace(hour=int(tm[1]) if tm else 12,
                                        minute=int(tm[2]) if tm else 0)
                    out.append(mk("Telegram", text[:100], "", start, None,
                                  f"https://t.me/{post}", text, time_known=bool(tm)))
                    break
    return out


def fetch_manual():
    """Ручные события из manual.json (например, домашние матчи из расписания клуба)."""
    p = Path("manual.json")
    if not p.exists():
        return []
    out = []
    for m in json.loads(p.read_text(encoding="utf-8")):
        start = datetime.strptime(f"{m['date']} {m.get('time', '19:00')}",
                                  "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        end = None
        if m.get("end"):
            end = datetime.strptime(f"{m['date']} {m['end']}",
                                    "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        out.append(mk("manual", m.get("title", ""), m.get("place", ""), start, end,
                      m.get("url", ""), "", level=m.get("level", "high"),
                      address=m.get("address", "")))
    return out


# ───────────────────────────────── ФИЛЬТР ──────────────────────────────────

def norm(s):
    """Строчные буквы, дефисы с пробелами вокруг схлопнуты: «Сибирь - Арена» -> «сибирь-арена»."""
    return re.sub(r"\s*[-–]\s*", "-", s.lower())


def detect_kind(ev):
    title = ev["title"].lower()
    text = ev["text"][:300].lower()
    for name, words in KINDS:
        if any(w in title or w in text for w in words):
            return name
    return ev.get("hint") or "событие"


def classify(ev):
    """Возвращает ((тип, уровень), '') или (None, причина отказа)."""
    title = ev["title"].lower()
    if ev["src"] != "Экспоцентр" and any(w in title for w in EXCLUDE):
        return None, "исключено"
    level = ev["level"]
    if not level:
        hay = norm(ev["place"]) or norm(f"{title} {ev['text'][:200]}")
        if any(v in hay for v in HIGH_VENUES):
            level = "high"
        elif any(v in hay for v in MEDIUM_VENUES):
            level = "medium"
    if not level:
        return None, "площадка не в списке"
    kind = detect_kind(ev)
    if kind == "событие" and level == "medium":
        return None, "тип не подходит"
    return (kind, level), ""


def norm_title(s):
    return re.sub(r"[^0-9a-zа-яё]+", "", s.lower())


def same_event(a, b):
    """Одно и то же событие из разных источников: то же время начала и похожее название."""
    if a["start"] != b["start"]:
        return False
    ta, tb = norm_title(a["title"]), norm_title(b["title"])
    if not ta or not tb:
        return False
    return ta == tb or ta in tb or tb in ta or difflib.SequenceMatcher(None, ta, tb).ratio() >= 0.8


def estimate_end(ev):
    if ev["end"]:
        return ev["end"], False
    return ev["start"] + timedelta(minutes=DURATION[ev["kind"]]), True


# ───────────────────────────────── ОТПРАВКА ────────────────────────────────

def venue_address(ev):
    if ev.get("address"):
        return ev["address"]
    p = norm(ev["place"])
    for key, addr in VENUE_ADDRESS.items():
        if key in p:
            return addr
    return ""


def map_url(ev):
    """Ссылка на поиск площадки в 2ГИС (откроется в приложении, если оно стоит)."""
    return "https://2gis.ru/novosibirsk/search/" + quote(ev["place"]) if ev["place"] else ""


def fmt_event(ev):
    end, est = estimate_end(ev)
    out_to = end + timedelta(minutes=EXIT_WINDOW_MIN)
    title = html.escape(ev["title"][:100])
    place = html.escape(ev["place"]) if ev["place"] else "площадка не указана"
    addr = venue_address(ev)
    if addr:
        place += ", " + html.escape(addr)
    t = f"{ev['start']:%H:%M}" + ("" if ev["time_known"] else " (время уточнить)")
    level = "🔥 Спрос: высокий" if ev["level"] == "high" else "🟡 Спрос: средний"
    lines = [
        f"{EMOJI[ev['kind']]} <b>{title}</b>",
        f"🕒 {t} · 📍 {place}",
        f"🚕 разъезд ≈ {end:%H:%M}–{out_to:%H:%M}" + (" (оценка)" if est else ""),
        level,
    ]
    links = []
    if ev["url"]:
        links.append(f'<a href="{html.escape(ev["url"], quote=True)}">ссылка</a>')
    if map_url(ev):
        links.append(f'<a href="{html.escape(map_url(ev), quote=True)}">на карте</a>')
    if links:
        lines.append(" · ".join(links))
    return "\n".join(lines)


def split_blocks(blocks, limit=3800):
    pieces = []
    for b in blocks:  # блок длиннее лимита режем по строкам, иначе Telegram его не примет
        while len(b) > limit:
            cut = b.rfind("\n", 0, limit)
            cut = cut if cut > limit // 2 else limit
            pieces.append(b[:cut])
            b = b[cut:].lstrip("\n")
        pieces.append(b)
    chunks, cur = [], ""
    for b in pieces:
        if cur and len(cur) + len(b) + 2 > limit:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n\n{b}" if cur else b
    if cur:
        chunks.append(cur)
    return chunks


def tg_post(text, html_mode=True):
    payload = {"chat_id": TG_CHAT_ID, "text": text, "disable_web_page_preview": True}
    if html_mode:
        payload["parse_mode"] = "HTML"
    return requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                         json=payload, timeout=30)


def send(blocks):
    """Шлёт части по очереди. Если Telegram не принял разметку - повторяет простым текстом.
    Сбой одной части не мешает отправить остальные; об ошибках сообщает в конце."""
    failures = []
    for chunk in split_blocks(blocks):
        if DRY_RUN:
            print(chunk, "\n" + "-" * 40)
            continue
        try:
            r = tg_post(chunk)
            if not r.ok:
                plain = re.sub(r'<a href="([^"]*)">([^<]*)</a>', r"\2: \1", chunk)
                plain = html.unescape(re.sub(r"<[^>]+>", "", plain))[:4000]
                r = tg_post(plain, html_mode=False)
            if not r.ok:
                failures.append(f"HTTP {r.status_code} {r.text[:150]}")
        except requests.RequestException:
            failures.append("сетевая ошибка")
    if failures:
        raise RuntimeError("Telegram: " + "; ".join(failures))


# ────────────────────────────────── ГЛАВНОЕ ────────────────────────────────

def main():
    if not DRY_RUN and not (TG_TOKEN and TG_CHAT_ID):
        sys.exit("Не заданы секреты TG_TOKEN и TG_CHAT_ID")

    now = datetime.now(NSK)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    win_end = day0 + timedelta(days=2)
    today, tomorrow = day0.date(), (day0 + timedelta(days=1)).date()

    raw, errors = [], []
    sources = [("Афиша.ру", lambda: fetch_afisha(day0, win_end)),
               ("Кассы.ру", lambda: fetch_kassy(day0, win_end)),
               ("Локомотив", lambda: fetch_loko(day0, win_end)),
               ("Экспоцентр", lambda: fetch_expo(day0, win_end)),
               ("ХК Сибирь", lambda: fetch_hc(day0, win_end)),
               ("Telegram", lambda: fetch_tg(day0)),
               ("manual.json", fetch_manual)]
    for name, fn in sources:
        try:
            raw += fn()
        except Exception as ex:  # один упавший источник не должен ронять остальные
            errors.append(f"{name}: {ex}")

    events, rejected, uniq = [], [], []
    for ev in raw:
        if not (day0 <= ev["start"] < win_end):
            continue
        if any(same_event(ev, u) for u in uniq):
            continue
        uniq.append(ev)
        res, why = classify(ev)
        if res is None:
            if why == "площадка не в списке" and detect_kind(ev) != "событие":
                rejected.append(f"{ev['title'][:60]} — {ev['place'] or '?'}")
            continue
        ev["kind"], ev["level"] = res
        events.append(ev)
    events.sort(key=lambda e: e["start"])

    if MODE == "evening":
        events = [e for e in events if e["start"].date() == today and
                  estimate_end(e)[0] + timedelta(minutes=EXIT_WINDOW_MIN) > now]
        if events:
            send(["🌆 <b>Сегодня вечером</b>"] + [fmt_event(e) for e in events])
    else:
        blocks = ["🚕 <b>Спрос на сегодня и завтра</b>"]
        for label, d in (("Сегодня", today), ("Завтра", tomorrow)):
            items = [e for e in events if e["start"].date() == d]
            if items:
                blocks.append(f"📅 <b>{label}, {d:%d.%m}</b>")
                blocks += [fmt_event(e) for e in items]
        if not events:
            blocks.append("Крупных событий не нашёл.")
        if errors:
            blocks.append("⚠️ Часть источников не ответила, данные неполные:\n" +
                          html.escape("\n".join(errors)))
        send(blocks)

    if MANUAL_RUN:  # диагностика только при ручном запуске
        per_src = {}
        for ev in uniq:
            per_src[ev["src"]] = per_src.get(ev["src"], 0) + 1
        per_src_txt = ", ".join(f"{k}: {v}" for k, v in per_src.items()) or "ничего"
        diag = ["ℹ️ <b>Диагностика (ручной запуск)</b>",
                f"Уникальных событий на сегодня-завтра: {len(uniq)} ({html.escape(per_src_txt)})",
                f"Прошли фильтр: {len(events)}"]
        if DIAG:
            diag.append("Страницы источников:\n" + html.escape("\n".join(DIAG)))
        sample = uniq[:8]
        if sample:
            diag.append("Как разобраны первые карточки:\n" + html.escape("\n".join(
                f"• {e['src']}: {e['title'][:34]} | {e['place'][:22]} | {e['start']:%d.%m %H:%M}"
                for e in sample)))
        if rejected:
            diag.append("Похожи на матчи/концерты, но площадки нет в списке "
                        "(добавь в HIGH_VENUES / MEDIUM_VENUES):\n" +
                        html.escape("\n".join("• " + r for r in rejected[:10])))
        if errors:
            diag.append("Ошибки:\n" + html.escape("\n".join(errors)))
        send(diag)

    if errors:  # предупреждение уже ушло в Telegram; запуск не красим, чтобы не путать
        print("\n".join(errors), file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as ex:  # неожиданный сбой: сообщаем в Telegram и только потом падаем
        try:
            send([html.escape(f"⚠️ Бот не отработал: {type(ex).__name__}: {str(ex)[:300]}")])
        except Exception:
            pass
        raise#!/usr/bin/env python3
"""Агент для таксиста: матчи, концерты и массовые события в Новосибирске
на сегодня и завтра -> личное сообщение в Telegram.

Источники: Афиша.ру, Кассы.ру (nsk.kassy.ru), сайт ВК «Локомотив» (домашние
матчи), публичные Telegram-каналы (по желанию), ручной файл manual.json.
Спектакли, детские и прочая «мелочь» отбрасываются.

Режимы (переменная MODE):
  morning - дайджест на сегодня и завтра (по умолчанию)
  evening - только сегодняшний вечер, молчит, если нечего показать
"""
import difflib
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

# ───────────────────────── НАСТРОЙКИ (правь здесь) ─────────────────────────

# Площадки, где событие даёт ВЫСОКИЙ спрос (подстрока, строчными буквами;
# дефисы с пробелами вокруг при сравнении схлопываются: «Сибирь - Арена» = «сибирь-арена»)
HIGH_VENUES = [
    "сибирь-арена", "сибирь арена", "ледовый дворец", "экспоцентр",
    "центральный стадион", "спартак",
]
# Площадки со СРЕДНИМ спросом
# (Мелкие залы вроде филармонии, ДК Горького, ДК Октябрьской революции убраны: их можно вернуть сюда.)
MEDIUM_VENUES = [
    "железнодорожников", "центральный парк", "площадь ленина",
    "локомотив-арена", "маяковского",
]
# Публичные Telegram-каналы с афишей города (имя без @). Пусто = не используем.
TG_CHANNELS = []

# Слова в названии, по которым событие выбрасываем
EXCLUDE = ["мастер-класс", "лекци", "экскурси", "выставк", "кинопоказ",
           "воркшоп", "квиз", "спектакл", "конкурс", "детск", "школ", "студи",
           "отчётн", "отчетн", "иммерсион"]
# Разделы Афиши (первая часть ссылки), которые не берём
SKIP_SECTIONS = {"exhibition", "excursion", "movie", "cinema", "museum",
                 "performance", "musical", "kids"}
# Подсказка типа события по разделу Афиши
SECTION_KIND = {"concert": "концерт", "standup": "шоу", "sport": "матч",
                "sports": "матч", "festival": "праздник"}
# Разделы Кассы.ру, которые берём (остальное - театр, детские, музеи... - мимо)
KASSY_CATS = {"koncerty-i-shou": "концерт", "sport": "матч", "filarmoniya": "концерт"}

# Тип события: (название, ключевые слова)
KINDS = [
    ("хоккей", ["хоккей", "кхл", "хк сибирь", "хк «сибирь»"]),
    ("футбол", ["футбол"]),
    ("баскетбол", ["баскетбол"]),
    ("матч", ["матч", "волейбол", "гандбол", "регби", "турнир", "кубок",
              "чемпионат", "бокс", "мма", "единоборств"]),
    ("концерт", ["концерт", "гастроли", "оркестр", "выступление", "тур "]),
    ("шоу", ["шоу", "представление", "цирк", "стендап", "стенд-ап"]),
    ("праздник", ["фестиваль", "ярмарка", "праздник", "масленица", "салют",
                  "день города", "ёлк", "елк", "новогодн"]),
    ("выставка", ["выставк", "форум", "конгресс"]),
]
# Примерная длительность в минутах (для оценки времени разъезда)
DURATION = {"хоккей": 150, "футбол": 120, "баскетбол": 120, "матч": 120,
            "концерт": 130, "шоу": 120, "праздник": 180, "выставка": 480, "событие": 120}
EMOJI = {"хоккей": "🏒", "футбол": "⚽", "баскетбол": "🏀", "матч": "🏆",
         "концерт": "🎤", "шоу": "🎭", "праздник": "🎉", "выставка": "🏛️", "событие": "📍"}
EXIT_WINDOW_MIN = 60  # сколько минут после конца события считаем «разъездом»

# Адреса площадок: часть названия строчными буквами (дефисы без пробелов) -> адрес.
# Здесь только те, что я нашёл в открытых источниках; остальные допиши сам
# (например: "локомотив-арена": "ул. ..., 00"). Для площадок без адреса даётся ссылка «на карте».
VENUE_ADDRESS = {
    "сибирь-арена": "ул. Немировича-Данченко, 148",
    "сибирь арена": "ул. Немировича-Данченко, 148",
    "ледовый дворец": "ул. Богдана Хмельницкого, 23",   # старый ЛДС «Сибирь»
    "экспоцентр": "ул. Станционная, 104",
}

# Названия соперников волейбольного «Локомотива» по имени картинки на сайте клуба
LOKO_OPP = {
    "belogore": "Белогорье", "dinamo": "Динамо", "zenit": "Зенит (СПб)",
    "zenit-kazan": "Зенит-Казань", "kuzbass": "Кузбасс", "nova": "Нова",
    "dinamo-lo": "Динамо-ЛО", "iaroslavich": "Ярославич", "gorkii": "Горький",
    "fakel-iamal": "Факел Ямал", "gazprom-iugra": "Газпром-Югра",
    "dinamo-ural": "Динамо-Урал", "orenburzhe": "Оренбуржье", "mgtu": "МГТУ",
}

# ──────────────────────────────── ТЕХНИЧЕСКОЕ ───────────────────────────────

NSK = timezone(timedelta(hours=7))  # Новосибирск, без перехода на летнее время
TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")
MODE = os.environ.get("MODE", "morning")
DRY_RUN = os.environ.get("DRY_RUN") == "1"
MANUAL_RUN = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "ru-RU,ru;q=0.9",
}
TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
DIAG = []  # строки диагностики по страницам источников

MON = "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
MONTHS = {m: i + 1 for i, m in enumerate(MON.split("|"))}
MONTH_SLUG = ["yanvarya", "fevralya", "marta", "aprelya", "maya", "iyunya",
              "iyulya", "avgusta", "sentyabrya", "oktyabrya", "noyabrya", "dekabrya"]


def mk(src, title, place, start, end=None, url="", text="",
       time_known=True, level=None, hint=None, address=""):
    return {"src": src, "title": (title or "").strip(), "place": (place or "").strip(),
            "start": start, "end": end, "url": url or "", "text": text or "",
            "time_known": time_known, "level": level, "hint": hint, "address": address or ""}


def flatten(html_text, sep="\n", imgs=False):
    """HTML -> текст, где каждая ссылка превращена в [текст](адрес).
    imgs=True: картинки с alt превращаются в §alt§."""
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    if imgs:
        for img in list(soup.find_all("img", alt=True)):
            try:
                img.replace_with(f"§{img['alt']}§")
            except ValueError:
                continue
    for a in list(soup.find_all("a", href=True)):
        label = a.get_text(" ", strip=True).replace("\n", " ")
        try:
            a.replace_with(f"[{label}]({a['href']})")
        except ValueError:
            continue
    return soup.get_text(sep, strip=True)


def make_dt(day, mon_name, year, hh, mm, day0):
    """Дата из кусочков; без года - ближайший подходящий. None, если дата кривая."""
    try:
        y = int(year) if year else day0.year
        start = datetime(y, MONTHS[mon_name], int(day), hh, mm, tzinfo=NSK)
        if not year and start < day0 - timedelta(days=60):
            start = start.replace(year=y + 1)
        return start
    except (ValueError, KeyError):
        return None


def fetch_pages(label, urls, parse, day0, win_end, need_cards=True, hint=None):
    """Скачивает страницы, разбирает parse(html, day0) -> (события, карточек, всего)."""
    out, ok_pages, matched_total, hinted = [], 0, 0, False
    for i, url in enumerate(urls):
        if i:
            time.sleep(1)
        path = re.sub(r"^https?://[^/]+", "", url) or "/"
        try:
            r = requests.get(url, headers=UA, timeout=30)
        except requests.RequestException as ex:
            DIAG.append(f"{label} {path}: нет соединения ({type(ex).__name__})")
            continue
        if r.status_code != 200:
            DIAG.append(f"{label} {path}: HTTP {r.status_code}")
            continue
        ok_pages += 1
        evs, matched, total = parse(r.text, day0, url)
        matched_total += matched
        if matched == 0 and hint and not hinted:  # покажем, что реально лежит на странице
            idx = r.text.find(hint)
            if idx >= 0:
                hinted = True
                DIAG.append("  ↳ фрагмент страницы: " +
                            re.sub(r"\s+", " ", r.text[max(0, idx - 150):idx + 750]))
        in_win = [e for e in evs if day0 <= e["start"] < win_end]
        out += in_win
        DIAG.append(f"{label} {path}: карточек {matched}" +
                    (f" (всего на сайте {total})" if total else "") +
                    f", в окне {len(in_win)}")
    if ok_pages == 0:
        raise RuntimeError(f"{label}: ни одна страница не открылась")
    if need_cards and matched_total == 0:
        raise RuntimeError(f"{label}: страницы открылись, но карточек событий не найдено "
                           "(формат сайта мог измениться)")
    return out


# ───────────────────────────────── АФИША.РУ ────────────────────────────────

def path_of(href):
    """Адрес без домена, параметров и якоря: '/concert/x-1/'."""
    return re.sub(r"^https?://[^/]+", "", href).split("?")[0].split("#")[0]


EVENT_PATH = re.compile(r"^/(?!novosibirsk/)([a-z_\-]+)/[a-z0-9_\-]+-\d+/?$")  # /concert/nazvanie-123/
VENUE_PATH = re.compile(r"^/novosibirsk/[a-z_\-]+/[a-z0-9_\-]+-\d+/?$")       # /novosibirsk/sportbuilding/arena-55/
PRICE_RE = re.compile(r"₽|^от\s|^билет", re.I)
WHEN_RE = re.compile(
    r"(?P<days>\d{1,2}(?:\s*(?:,|и)\s*\d{1,2})*)\s+(?P<mon>" + MON + r")"
    r"(?:\s+(?P<year>\d{4}))?(?:\s+в\s+(?P<hh>\d{1,2}):(?P<mm>\d{2}))?")


def afisha_urls(day0):
    base = "https://www.afisha.ru/novosibirsk/events/"
    urls = []
    for i in (0, 1):
        d = day0 + timedelta(days=i)
        slug = f"{d.day:02d}-{MONTH_SLUG[d.month - 1]}"
        urls += [f"{base}{slug}/concerts/", f"{base}{slug}/"]
    urls.append("https://www.afisha.ru/novosibirsk/sports/")
    return urls


def page_day_of(url, day0):
    """Для адреса вида /events/28-noyabrya/ вернуть эту дату, иначе None."""
    m = re.search(r"/events/(\d{2})-([a-z]+)/", url)
    if not m or m.group(2) not in MONTH_SLUG:
        return None
    return make_dt(m.group(1), MON.split("|")[MONTH_SLUG.index(m.group(2))], None, 12, 0, day0)


def parse_when(text, day0):
    """Первая дата вида '27 ноября в 20:00' -> [(datetime, время_известно)].
    Диапазоны 'до 27 декабря' пропускаем."""
    low = text.lower()
    for m in WHEN_RE.finditer(low):
        if re.search(r"до\s*$", low[max(0, m.start() - 4):m.start()]):
            continue
        hh = int(m["hh"]) if m["hh"] else None
        res = []
        for d in re.findall(r"\d{1,2}", m["days"]):
            start = make_dt(d, m["mon"], m["year"], hh if hh is not None else 12,
                            int(m["mm"]) if m["mm"] else 0, day0)
            if start:
                res.append((start, hh is not None))
        if res:
            return res
    return []


def parse_afisha(html_text, day0, url=""):
    """Ищем ссылки на площадки; от каждой поднимаемся к карточке, где есть ссылка на событие."""
    soup = BeautifulSoup(html_text, "html.parser")
    page_day = page_day_of(url, day0)
    tm = re.search(r"Показать еще\s+\d+\s+из\s+(\d+)", soup.get_text(" ", strip=True))
    total = int(tm.group(1)) if tm else None
    events, matched, seen = [], 0, set()
    for va in soup.find_all("a", href=True):
        venue = va.get_text(" ", strip=True)
        if not venue or not VENUE_PATH.match(path_of(va["href"])):
            continue
        card, title_a = va.parent, None
        for _ in range(7):
            if card is None:
                break
            for a in card.find_all("a", href=True):
                label = a.get_text(" ", strip=True)
                if label and not PRICE_RE.search(label) and EVENT_PATH.match(path_of(a["href"])):
                    title_a = a
                    break
            if title_a:
                break
            card = card.parent
        if not title_a:
            continue
        href = title_a["href"]
        key = (path_of(href), venue, card.get_text(" ", strip=True)[:200])
        if key in seen:
            continue
        seen.add(key)
        matched += 1
        section = EVENT_PATH.match(path_of(href)).group(1)
        if section in SKIP_SECTIONS:
            continue
        url = href if href.startswith("http") else "https://www.afisha.ru" + path_of(href)
        ctext = card.get_text(" ", strip=True)
        whens = parse_when(ctext, day0)
        if not whens and page_day:  # на странице дня могут писать только «в 20:00»
            low = ctext.lower()
            tm2 = re.search(r"\bв\s+(\d{1,2}):(\d{2})\b", low)
            if tm2 and not re.search(r"до\s+\d{1,2}\s+(?:" + MON + ")", low):
                whens = [(page_day.replace(hour=int(tm2[1]), minute=int(tm2[2])), True)]
        for start, known in whens:
            events.append(mk("Афиша.ру", title_a.get_text(" ", strip=True), venue, start, None,
                             url, "", time_known=known, hint=SECTION_KIND.get(section)))
    return events, matched, total


def fetch_afisha(day0, win_end):
    return fetch_pages("Афиша", afisha_urls(day0), parse_afisha, day0, win_end,
                       hint="/concert/")


# ───────────────────────────────── КАССЫ.РУ ────────────────────────────────

KASSY_EVENT_PATH = re.compile(r"^/events/([a-z0-9\-]+)/\d+-\d+/?$")      # /events/koncerty-i-shou/3-71802409/
KASSY_VENUE_PATH = re.compile(r"^/venue/[a-z0-9\-]+-\d+/?$")             # /venue/lokomotiv-arena-205/ (без зала)
KASSY_DATE_RE = re.compile(r"(\d{1,2})\s+(" + MON + r")\s+(\d{4})\s+(\d{1,2}):(\d{2})")


def parse_kassy(html_text, day0, url=""):
    """Ищем ссылки на события; от каждой поднимаемся к карточке, где есть площадка и дата."""
    soup = BeautifulSoup(html_text, "html.parser")
    events, matched, seen = [], 0, set()
    for ta in soup.find_all("a", href=True):
        m = KASSY_EVENT_PATH.match(path_of(ta["href"]))
        title = ta.get_text(" ", strip=True)
        if not m or not title or title.lower() == "купить":
            continue
        card, va, dm = ta.parent, None, None
        for _ in range(7):
            if card is None:
                break
            va = next((a for a in card.find_all("a", href=True)
                       if a.get_text(strip=True) and KASSY_VENUE_PATH.match(path_of(a["href"]))), None)
            dm = KASSY_DATE_RE.search(card.get_text(" ", strip=True))
            if va and dm:
                break
            card = card.parent
        if not (va and dm):
            continue
        key = (path_of(ta["href"]), dm.group(0))
        if key in seen:
            continue
        seen.add(key)
        matched += 1
        hint = KASSY_CATS.get(m.group(1))
        if not hint:
            continue
        start = make_dt(dm.group(1), dm.group(2), dm.group(3), int(dm.group(4)), int(dm.group(5)), day0)
        if start:
            events.append(mk("Кассы.ру", title, va.get_text(" ", strip=True), start, None,
                             "https://nsk.kassy.ru" + path_of(ta["href"]), "", hint=hint))
    return events, matched, None


def fetch_kassy(day0, win_end):
    base = "https://nsk.kassy.ru"
    return fetch_pages("Кассы", [f"{base}/", f"{base}/events/range-today/",
                                 f"{base}/events/sport/"],
                       parse_kassy, day0, win_end, hint="/venue/")


# ────────────────────── ВОЛЕЙБОЛЬНЫЙ «ЛОКОМОТИВ» (сайт клуба) ──────────────────

# Блок «Календарь игр»: город / турнир / «29 ноября 2026» / «19:00»
LOKO_RE = re.compile(
    r"(?m)^(?P<city>[^\n§\[]+)\n(?P<tour>(?:Чемпионат|Кубок|Суперкубок|Спартакиада|Лига)[^\n]*)\n"
    r"(?P<day>\d{1,2})\s+(?P<mon>" + MON + r")\s+(?P<year>\d{4})"
    r"(?:\n(?P<hh>\d{1,2}):(?P<mm>\d{2}))?$")


def parse_loko(html_text, day0, url=""):
    text = flatten(html_text, imgs=True)
    if "Календарь игр" not in text:
        raise RuntimeError("Локомотив: на странице нет блока «Календарь игр» (формат мог измениться)")
    events, matched, prev_end = [], 0, 0
    for m in LOKO_RE.finditer(text):
        matched += 1
        segment = text[prev_end:m.start()]
        prev_end = m.end()
        if m["city"].strip() != "Новосибирск":
            continue  # выезд
        slugs = [s for s in re.findall(r"§([a-z0-9\-]+)§", segment) if s != "lokomotiv"]
        opp = LOKO_OPP.get(slugs[-1], slugs[-1]) if slugs else "соперник"
        hh = int(m["hh"]) if m["hh"] else None
        start = make_dt(m["day"], m["mon"], m["year"], hh if hh is not None else 12,
                        int(m["mm"]) if m["mm"] else 0, day0)
        if start:
            events.append(mk("Локомотив", f"Волейбол: Локомотив — {opp}", "Локомотив-Арена",
                             start, None, "https://www.lokovolley.com/", m["tour"],
                             time_known=hh is not None, hint="матч"))
    return events, matched, None


def fetch_loko(day0, win_end):
    return fetch_pages("Локомотив", ["https://www.lokovolley.com/"], parse_loko,
                       day0, win_end, need_cards=False)


# ─────────────────────────── ЭКСПОЦЕНТР (novosibexpo.ru) ──────────────────────

EXPO_BASE = "https://www.novosibexpo.ru"
EXPO_SKIP = ("/category/", "/archive", "/index", "/events.html", "/registration", "/visitors/")
EXPO_RANGE_NUM = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})\s*[-–—]\s*(\d{1,2})\.(\d{1,2})\.(\d{4})")
EXPO_NUM = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
EXPO_RU = re.compile(r"(\d{1,2})(?:\s*[-–—]\s*(\d{1,2}))?\s+(" + MON + r")(?:\s+(\d{4}))?")


def expo_range(text, day0):
    """Даты события в тексте карточки -> (первый день, последний день, найденный текст) или None."""
    try:
        m = EXPO_RANGE_NUM.search(text)
        if m:
            return (datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=NSK),
                    datetime(int(m[6]), int(m[5]), int(m[4]), tzinfo=NSK), m.group(0))
        m = EXPO_NUM.search(text)
        if m:
            a = datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=NSK)
            return a, a, m.group(0)
        m = EXPO_RU.search(text.lower())
        if m:
            a = make_dt(m[1], m[3], m[4], 10, 0, day0)
            b = make_dt(m[2] or m[1], m[3], m[4], 10, 0, day0)
            if a and b:
                return a, b, m.group(0)
    except ValueError:
        pass
    return None


def expo_event_link(a):
    """(адрес, название), если ссылка похожа на карточку события Экспоцентра, иначе None."""
    p = path_of(a["href"])
    title = a.get_text(" ", strip=True)
    if (p.startswith("/calendar/") and p.endswith(".html") and len(title) >= 8
            and not any(s in p for s in EXPO_SKIP)):
        return p, title
    return None


def parse_expo(html_text, day0, url=""):
    """Ссылки вида /calendar/....html -> события; даты ищем в тексте карточки."""
    soup = BeautifulSoup(html_text, "html.parser")
    hint = "концерт" if "koncerti" in url else "выставка"
    events, matched, seen, samples = [], 0, set(), []
    for a in soup.find_all("a", href=True):
        link = expo_event_link(a)
        if not link or link[0] in seen:
            continue
        p, title = link
        seen.add(p)
        card, rng = a.parent, None
        for _ in range(4):
            if card is None:
                break
            neighbours = {l[0] for x in card.find_all("a", href=True) if (l := expo_event_link(x))}
            if len(neighbours) > 1:  # захватили соседние карточки - чужую дату не берём
                break
            rng = expo_range(card.get_text(" ", strip=True), day0)
            if rng:
                break
            card = card.parent
        matched += 1
        if len(samples) < 6:
            samples.append(f"{title[:40]} | {rng[2] if rng else 'дата не найдена'}")
        if not rng:
            continue
        d1, d2 = rng[0].date(), rng[1].date()
        if d2 < d1 or (d2 - d1).days > 14:
            d2 = d1
        d = d1
        while d <= d2:
            start = datetime(d.year, d.month, d.day, 10, 0, tzinfo=NSK)
            if day0 <= start < day0 + timedelta(days=2):
                events.append(mk("Экспоцентр", title, "Новосибирск Экспоцентр", start, None,
                                 EXPO_BASE + p, "", time_known=False, level="medium", hint=hint))
            d += timedelta(days=1)
    if MANUAL_RUN:
        DIAG.append(f"Экспоцентр {path_of(url)} - примеры: " + ("; ".join(samples) or "ссылок на события не нашёл"))
        if matched == 0:
            DIAG.append("  ↳ текст страницы: " + soup.get_text(" | ", strip=True)[:500])
    return events, matched, None


def fetch_expo(day0, win_end):
    return fetch_pages("Экспоцентр", [f"{EXPO_BASE}/calendar/events.html",
                                      f"{EXPO_BASE}/calendar/category/koncerti_i_show.html"],
                       parse_expo, day0, win_end, need_cards=False)


# ─────────────────────────────── ХК «СИБИРЬ» (hcsibir.ru) ───────────────────────

# Команды КХЛ (как они подписаны на сайте клуба); длинные названия раньше коротких
HC_TEAMS = ["Металлург Мг", "Салават Юлаев", "Динамо Мн", "Динамо М", "Ак Барс", "ХК Сочи",
            "Северсталь", "Автомобилист", "Нефтехимик", "Авангард", "Адмирал", "Драконы",
            "Локомотив", "Спартак", "Торпедо", "Трактор", "Барыс", "ЦСКА", "Амур", "Лада", "СКА"]
# Карточка будущего домашнего матча на главной в «плоском» тексте:
# «Новосибирск, «Сибирь-Арена» Сибирь Новосибирск 30 ноября 30 НОЯ 19:30 ... Металлург Мг Магнитогорск»
HC_RE = re.compile(
    r"Новосибирск,\s*«Сибирь-Арена»\s+Сибирь\s+Новосибирск\s+(\d{1,2})\s+(" + MON + r")"
    r"\s+\d{1,2}\s+[А-ЯЁ]{3}\s+(\d{1,2}):(\d{2})(.{0,600}?)(?=Купить билет|\[\]\((?:https?://hcsibir\.ru)?/championship/|Новосибирск,\s*«|$)",
    re.S)


def parse_hc(html_text, day0, url=""):
    text = flatten(html_text, sep=" ")
    events, matched = [], 0
    for m in HC_RE.finditer(text):
        matched += 1
        rest = re.sub(r"\[[^\]]*\]\([^)]*\)", " ", m.group(5))
        found = [(rest.find(t), -len(t), t) for t in HC_TEAMS if t in rest]
        opp = min(found)[2] if found else "соперник"
        start = make_dt(m.group(1), m.group(2), None, int(m.group(3)), int(m.group(4)), day0)
        if start:
            events.append(mk("ХК Сибирь", f"Хоккей КХЛ: Сибирь — {opp}", "Сибирь-Арена", start,
                             None, "https://hcsibir.ru/tickets/", "", hint="хоккей"))
    if MANUAL_RUN:
        DIAG.append("ХК Сибирь, ближайшие домашние матчи на главной: " + (
            "; ".join(f"{e['start']:%d.%m %H:%M} {e['title'].replace('Хоккей КХЛ: ', '')}" for e in events) or "не нашёл"))
    return events, matched, None


def fetch_hc(day0, win_end):
    return fetch_pages("ХК Сибирь", ["https://hcsibir.ru/"], parse_hc, day0, win_end,
                       need_cards=False, hint="Сибирь-Арена")


# ──────────────────────────── ДРУГИЕ ИСТОЧНИКИ ─────────────────────────────

def fetch_tg(day0):
    if not TG_CHANNELS:
        return []
    out = []
    for ch in TG_CHANNELS:
        r = requests.get(f"https://t.me/s/{ch}", headers=UA, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"t.me/s/{ch}: HTTP {r.status_code}")
        soup = BeautifulSoup(r.text, "html.parser")
        for m in soup.select("div.tgme_widget_message"):
            body = m.select_one(".tgme_widget_message_text")
            post = m.get("data-post")
            if not body or not post:
                continue
            text = body.get_text(" ", strip=True)
            low = text.lower()
            for i, word in ((0, "сегодня"), (1, "завтра")):
                day = day0 + timedelta(days=i)
                if day.strftime("%d.%m") in low or word in low:
                    tm = TIME_RE.search(text)
                    start = day.replace(hour=int(tm[1]) if tm else 12,
                                        minute=int(tm[2]) if tm else 0)
                    out.append(mk("Telegram", text[:100], "", start, None,
                                  f"https://t.me/{post}", text, time_known=bool(tm)))
                    break
    return out


def fetch_manual():
    """Ручные события из manual.json (например, домашние матчи из расписания клуба)."""
    p = Path("manual.json")
    if not p.exists():
        return []
    out = []
    for m in json.loads(p.read_text(encoding="utf-8")):
        start = datetime.strptime(f"{m['date']} {m.get('time', '19:00')}",
                                  "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        end = None
        if m.get("end"):
            end = datetime.strptime(f"{m['date']} {m['end']}",
                                    "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        out.append(mk("manual", m.get("title", ""), m.get("place", ""), start, end,
                      m.get("url", ""), "", level=m.get("level", "high"),
                      address=m.get("address", "")))
    return out


# ───────────────────────────────── ФИЛЬТР ──────────────────────────────────

def norm(s):
    """Строчные буквы, дефисы с пробелами вокруг схлопнуты: «Сибирь - Арена» -> «сибирь-арена»."""
    return re.sub(r"\s*[-–]\s*", "-", s.lower())


def detect_kind(ev):
    title = ev["title"].lower()
    text = ev["text"][:300].lower()
    for name, words in KINDS:
        if any(w in title or w in text for w in words):
            return name
    return ev.get("hint") or "событие"


def classify(ev):
    """Возвращает ((тип, уровень), '') или (None, причина отказа)."""
    title = ev["title"].lower()
    if ev["src"] != "Экспоцентр" and any(w in title for w in EXCLUDE):
        return None, "исключено"
    level = ev["level"]
    if not level:
        hay = norm(ev["place"]) or norm(f"{title} {ev['text'][:200]}")
        if any(v in hay for v in HIGH_VENUES):
            level = "high"
        elif any(v in hay for v in MEDIUM_VENUES):
            level = "medium"
    if not level:
        return None, "площадка не в списке"
    kind = detect_kind(ev)
    if kind == "событие" and level == "medium":
        return None, "тип не подходит"
    return (kind, level), ""


def norm_title(s):
    return re.sub(r"[^0-9a-zа-яё]+", "", s.lower())


def same_event(a, b):
    """Одно и то же событие из разных источников: то же время начала и похожее название."""
    if a["start"] != b["start"]:
        return False
    ta, tb = norm_title(a["title"]), norm_title(b["title"])
    if not ta or not tb:
        return False
    return ta == tb or ta in tb or tb in ta or difflib.SequenceMatcher(None, ta, tb).ratio() >= 0.8


def estimate_end(ev):
    if ev["end"]:
        return ev["end"], False
    return ev["start"] + timedelta(minutes=DURATION[ev["kind"]]), True


# ───────────────────────────────── ОТПРАВКА ────────────────────────────────

def venue_address(ev):
    if ev.get("address"):
        return ev["address"]
    p = norm(ev["place"])
    for key, addr in VENUE_ADDRESS.items():
        if key in p:
            return addr
    return ""


def map_url(ev):
    """Ссылка на поиск площадки в 2ГИС (откроется в приложении, если оно стоит)."""
    return "https://2gis.ru/novosibirsk/search/" + quote(ev["place"]) if ev["place"] else ""


def fmt_event(ev):
    end, est = estimate_end(ev)
    out_to = end + timedelta(minutes=EXIT_WINDOW_MIN)
    title = html.escape(ev["title"][:100])
    place = html.escape(ev["place"]) if ev["place"] else "площадка не указана"
    addr = venue_address(ev)
    if addr:
        place += ", " + html.escape(addr)
    t = f"{ev['start']:%H:%M}" + ("" if ev["time_known"] else " (время уточнить)")
    level = "🔥 Спрос: высокий" if ev["level"] == "high" else "🟡 Спрос: средний"
    lines = [
        f"{EMOJI[ev['kind']]} <b>{title}</b>",
        f"🕒 {t} · 📍 {place}",
        f"🚕 разъезд ≈ {end:%H:%M}–{out_to:%H:%M}" + (" (оценка)" if est else ""),
        level,
    ]
    links = []
    if ev["url"]:
        links.append(f'<a href="{html.escape(ev["url"], quote=True)}">ссылка</a>')
    if map_url(ev):
        links.append(f'<a href="{html.escape(map_url(ev), quote=True)}">на карте</a>')
    if links:
        lines.append(" · ".join(links))
    return "\n".join(lines)


def split_blocks(blocks, limit=3800):
    pieces = []
    for b in blocks:  # блок длиннее лимита режем по строкам, иначе Telegram его не примет
        while len(b) > limit:
            cut = b.rfind("\n", 0, limit)
            cut = cut if cut > limit // 2 else limit
            pieces.append(b[:cut])
            b = b[cut:].lstrip("\n")
        pieces.append(b)
    chunks, cur = [], ""
    for b in pieces:
        if cur and len(cur) + len(b) + 2 > limit:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n\n{b}" if cur else b
    if cur:
        chunks.append(cur)
    return chunks


def tg_post(text, html_mode=True):
    payload = {"chat_id": TG_CHAT_ID, "text": text, "disable_web_page_preview": True}
    if html_mode:
        payload["parse_mode"] = "HTML"
    return requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                         json=payload, timeout=30)


def send(blocks):
    """Шлёт части по очереди. Если Telegram не принял разметку - повторяет простым текстом.
    Сбой одной части не мешает отправить остальные; об ошибках сообщает в конце."""
    failures = []
    for chunk in split_blocks(blocks):
        if DRY_RUN:
            print(chunk, "\n" + "-" * 40)
            continue
        try:
            r = tg_post(chunk)
            if not r.ok:
                plain = re.sub(r'<a href="([^"]*)">([^<]*)</a>', r"\2: \1", chunk)
                plain = html.unescape(re.sub(r"<[^>]+>", "", plain))[:4000]
                r = tg_post(plain, html_mode=False)
            if not r.ok:
                failures.append(f"HTTP {r.status_code} {r.text[:150]}")
        except requests.RequestException:
            failures.append("сетевая ошибка")
    if failures:
        raise RuntimeError("Telegram: " + "; ".join(failures))


# ────────────────────────────────── ГЛАВНОЕ ────────────────────────────────

def main():
    if not DRY_RUN and not (TG_TOKEN and TG_CHAT_ID):
        sys.exit("Не заданы секреты TG_TOKEN и TG_CHAT_ID")

    now = datetime.now(NSK)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    win_end = day0 + timedelta(days=2)
    today, tomorrow = day0.date(), (day0 + timedelta(days=1)).date()

    raw, errors = [], []
    sources = [("Афиша.ру", lambda: fetch_afisha(day0, win_end)),
               ("Кассы.ру", lambda: fetch_kassy(day0, win_end)),
               ("Локомотив", lambda: fetch_loko(day0, win_end)),
               ("Экспоцентр", lambda: fetch_expo(day0, win_end)),
               ("ХК Сибирь", lambda: fetch_hc(day0, win_end)),
               ("Telegram", lambda: fetch_tg(day0)),
               ("manual.json", fetch_manual)]
    for name, fn in sources:
        try:
            raw += fn()
        except Exception as ex:  # один упавший источник не должен ронять остальные
            errors.append(f"{name}: {ex}")

    events, rejected, uniq = [], [], []
    for ev in raw:
        if not (day0 <= ev["start"] < win_end):
            continue
        if any(same_event(ev, u) for u in uniq):
            continue
        uniq.append(ev)
        res, why = classify(ev)
        if res is None:
            if why == "площадка не в списке" and detect_kind(ev) != "событие":
                rejected.append(f"{ev['title'][:60]} — {ev['place'] or '?'}")
            continue
        ev["kind"], ev["level"] = res
        events.append(ev)
    events.sort(key=lambda e: e["start"])

    if MODE == "evening":
        events = [e for e in events if e["start"].date() == today and
                  estimate_end(e)[0] + timedelta(minutes=EXIT_WINDOW_MIN) > now]
        if events:
            send(["🌆 <b>Сегодня вечером</b>"] + [fmt_event(e) for e in events])
    else:
        blocks = ["🚕 <b>Спрос на сегодня и завтра</b>"]
        for label, d in (("Сегодня", today), ("Завтра", tomorrow)):
            items = [e for e in events if e["start"].date() == d]
            if items:
                blocks.append(f"📅 <b>{label}, {d:%d.%m}</b>")
                blocks += [fmt_event(e) for e in items]
        if not events:
            blocks.append("Крупных событий не нашёл.")
        if errors:
            blocks.append("⚠️ Часть источников не ответила, данные неполные:\n" +
                          html.escape("\n".join(errors)))
        send(blocks)

    if MANUAL_RUN:  # диагностика только при ручном запуске
        per_src = {}
        for ev in uniq:
            per_src[ev["src"]] = per_src.get(ev["src"], 0) + 1
        per_src_txt = ", ".join(f"{k}: {v}" for k, v in per_src.items()) or "ничего"
        diag = ["ℹ️ <b>Диагностика (ручной запуск)</b>",
                f"Уникальных событий на сегодня-завтра: {len(uniq)} ({html.escape(per_src_txt)})",
                f"Прошли фильтр: {len(events)}"]
        if DIAG:
            diag.append("Страницы источников:\n" + html.escape("\n".join(DIAG)))
        sample = uniq[:8]
        if sample:
            diag.append("Как разобраны первые карточки:\n" + html.escape("\n".join(
                f"• {e['src']}: {e['title'][:34]} | {e['place'][:22]} | {e['start']:%d.%m %H:%M}"
                for e in sample)))
        if rejected:
            diag.append("Похожи на матчи/концерты, но площадки нет в списке "
                        "(добавь в HIGH_VENUES / MEDIUM_VENUES):\n" +
                        html.escape("\n".join("• " + r for r in rejected[:10])))
        if errors:
            diag.append("Ошибки:\n" + html.escape("\n".join(errors)))
        send(diag)

    if errors:
        print("\n".join(errors), file=sys.stderr)
        sys.exit(1)  # GitHub пришлёт письмо о падении


if __name__ == "__main__":
    main()#!/usr/bin/env python3
"""Агент для таксиста: матчи, концерты и массовые события в Новосибирске
на сегодня и завтра -> личное сообщение в Telegram.

Источники: Афиша.ру, Кассы.ру (nsk.kassy.ru), сайт ВК «Локомотив» (домашние
матчи), публичные Telegram-каналы (по желанию), ручной файл manual.json.
Спектакли, детские и прочая «мелочь» отбрасываются.

Режимы (переменная MODE):
  morning - дайджест на сегодня и завтра (по умолчанию)
  evening - только сегодняшний вечер, молчит, если нечего показать
"""
import difflib
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# ───────────────────────── НАСТРОЙКИ (правь здесь) ─────────────────────────

# Площадки, где событие даёт ВЫСОКИЙ спрос (подстрока, строчными буквами;
# дефисы с пробелами вокруг при сравнении схлопываются: «Сибирь - Арена» = «сибирь-арена»)
HIGH_VENUES = [
    "сибирь-арена", "сибирь арена", "ледовый дворец", "экспоцентр",
    "центральный стадион", "спартак",
]
# Площадки со СРЕДНИМ спросом
# (Мелкие залы вроде филармонии, ДК Горького, ДК Октябрьской революции убраны: их можно вернуть сюда.)
MEDIUM_VENUES = [
    "железнодорожников", "центральный парк", "площадь ленина",
    "локомотив-арена", "маяковского",
]
# Публичные Telegram-каналы с афишей города (имя без @). Пусто = не используем.
TG_CHANNELS = []

# Слова в названии, по которым событие выбрасываем
EXCLUDE = ["мастер-класс", "лекци", "экскурси", "выставк", "кинопоказ",
           "воркшоп", "квиз", "спектакл", "конкурс", "детск", "школ", "студи",
           "отчётн", "отчетн", "иммерсион"]
# Разделы Афиши (первая часть ссылки), которые не берём
SKIP_SECTIONS = {"exhibition", "excursion", "movie", "cinema", "museum",
                 "performance", "musical", "kids"}
# Подсказка типа события по разделу Афиши
SECTION_KIND = {"concert": "концерт", "standup": "шоу", "sport": "матч",
                "sports": "матч", "festival": "праздник"}
# Разделы Кассы.ру, которые берём (остальное - театр, детские, музеи... - мимо)
KASSY_CATS = {"koncerty-i-shou": "концерт", "sport": "матч", "filarmoniya": "концерт"}

# Тип события: (название, ключевые слова)
KINDS = [
    ("хоккей", ["хоккей", "кхл", "хк сибирь", "хк «сибирь»"]),
    ("футбол", ["футбол"]),
    ("баскетбол", ["баскетбол"]),
    ("матч", ["матч", "волейбол", "гандбол", "регби", "турнир", "кубок",
              "чемпионат", "бокс", "мма", "единоборств"]),
    ("концерт", ["концерт", "гастроли", "оркестр", "выступление", "тур "]),
    ("шоу", ["шоу", "представление", "цирк", "стендап", "стенд-ап"]),
    ("праздник", ["фестиваль", "ярмарка", "праздник", "масленица", "салют",
                  "день города", "ёлк", "елк", "новогодн"]),
    ("выставка", ["выставк", "форум", "конгресс"]),
]
# Примерная длительность в минутах (для оценки времени разъезда)
DURATION = {"хоккей": 150, "футбол": 120, "баскетбол": 120, "матч": 120,
            "концерт": 130, "шоу": 120, "праздник": 180, "выставка": 480, "событие": 120}
EMOJI = {"хоккей": "🏒", "футбол": "⚽", "баскетбол": "🏀", "матч": "🏆",
         "концерт": "🎤", "шоу": "🎭", "праздник": "🎉", "выставка": "🏛️", "событие": "📍"}
EXIT_WINDOW_MIN = 60  # сколько минут после конца события считаем «разъездом»

# Названия соперников волейбольного «Локомотива» по имени картинки на сайте клуба
LOKO_OPP = {
    "belogore": "Белогорье", "dinamo": "Динамо", "zenit": "Зенит (СПб)",
    "zenit-kazan": "Зенит-Казань", "kuzbass": "Кузбасс", "nova": "Нова",
    "dinamo-lo": "Динамо-ЛО", "iaroslavich": "Ярославич", "gorkii": "Горький",
    "fakel-iamal": "Факел Ямал", "gazprom-iugra": "Газпром-Югра",
    "dinamo-ural": "Динамо-Урал", "orenburzhe": "Оренбуржье", "mgtu": "МГТУ",
}

# ──────────────────────────────── ТЕХНИЧЕСКОЕ ───────────────────────────────

NSK = timezone(timedelta(hours=7))  # Новосибирск, без перехода на летнее время
TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")
MODE = os.environ.get("MODE", "morning")
DRY_RUN = os.environ.get("DRY_RUN") == "1"
MANUAL_RUN = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "ru-RU,ru;q=0.9",
}
TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
DIAG = []  # строки диагностики по страницам источников

MON = "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
MONTHS = {m: i + 1 for i, m in enumerate(MON.split("|"))}
MONTH_SLUG = ["yanvarya", "fevralya", "marta", "aprelya", "maya", "iyunya",
              "iyulya", "avgusta", "sentyabrya", "oktyabrya", "noyabrya", "dekabrya"]


def mk(src, title, place, start, end=None, url="", text="",
       time_known=True, level=None, hint=None):
    return {"src": src, "title": (title or "").strip(), "place": (place or "").strip(),
            "start": start, "end": end, "url": url or "", "text": text or "",
            "time_known": time_known, "level": level, "hint": hint}


def flatten(html_text, sep="\n", imgs=False):
    """HTML -> текст, где каждая ссылка превращена в [текст](адрес).
    imgs=True: картинки с alt превращаются в §alt§."""
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    if imgs:
        for img in list(soup.find_all("img", alt=True)):
            try:
                img.replace_with(f"§{img['alt']}§")
            except ValueError:
                continue
    for a in list(soup.find_all("a", href=True)):
        label = a.get_text(" ", strip=True).replace("\n", " ")
        try:
            a.replace_with(f"[{label}]({a['href']})")
        except ValueError:
            continue
    return soup.get_text(sep, strip=True)


def make_dt(day, mon_name, year, hh, mm, day0):
    """Дата из кусочков; без года - ближайший подходящий. None, если дата кривая."""
    try:
        y = int(year) if year else day0.year
        start = datetime(y, MONTHS[mon_name], int(day), hh, mm, tzinfo=NSK)
        if not year and start < day0 - timedelta(days=60):
            start = start.replace(year=y + 1)
        return start
    except (ValueError, KeyError):
        return None


def fetch_pages(label, urls, parse, day0, win_end, need_cards=True, hint=None):
    """Скачивает страницы, разбирает parse(html, day0) -> (события, карточек, всего)."""
    out, ok_pages, matched_total, hinted = [], 0, 0, False
    for i, url in enumerate(urls):
        if i:
            time.sleep(1)
        path = re.sub(r"^https?://[^/]+", "", url) or "/"
        try:
            r = requests.get(url, headers=UA, timeout=30)
        except requests.RequestException as ex:
            DIAG.append(f"{label} {path}: нет соединения ({type(ex).__name__})")
            continue
        if r.status_code != 200:
            DIAG.append(f"{label} {path}: HTTP {r.status_code}")
            continue
        ok_pages += 1
        evs, matched, total = parse(r.text, day0, url)
        matched_total += matched
        if matched == 0 and hint and not hinted:  # покажем, что реально лежит на странице
            idx = r.text.find(hint)
            if idx >= 0:
                hinted = True
                DIAG.append("  ↳ фрагмент страницы: " +
                            re.sub(r"\s+", " ", r.text[max(0, idx - 150):idx + 750]))
        in_win = [e for e in evs if day0 <= e["start"] < win_end]
        out += in_win
        DIAG.append(f"{label} {path}: карточек {matched}" +
                    (f" (всего на сайте {total})" if total else "") +
                    f", в окне {len(in_win)}")
    if ok_pages == 0:
        raise RuntimeError(f"{label}: ни одна страница не открылась")
    if need_cards and matched_total == 0:
        raise RuntimeError(f"{label}: страницы открылись, но карточек событий не найдено "
                           "(формат сайта мог измениться)")
    return out


# ───────────────────────────────── АФИША.РУ ────────────────────────────────

def path_of(href):
    """Адрес без домена, параметров и якоря: '/concert/x-1/'."""
    return re.sub(r"^https?://[^/]+", "", href).split("?")[0].split("#")[0]


EVENT_PATH = re.compile(r"^/(?!novosibirsk/)([a-z_\-]+)/[a-z0-9_\-]+-\d+/?$")  # /concert/nazvanie-123/
VENUE_PATH = re.compile(r"^/novosibirsk/[a-z_\-]+/[a-z0-9_\-]+-\d+/?$")       # /novosibirsk/sportbuilding/arena-55/
PRICE_RE = re.compile(r"₽|^от\s|^билет", re.I)
WHEN_RE = re.compile(
    r"(?P<days>\d{1,2}(?:\s*(?:,|и)\s*\d{1,2})*)\s+(?P<mon>" + MON + r")"
    r"(?:\s+(?P<year>\d{4}))?(?:\s+в\s+(?P<hh>\d{1,2}):(?P<mm>\d{2}))?")


def afisha_urls(day0):
    base = "https://www.afisha.ru/novosibirsk/events/"
    urls = []
    for i in (0, 1):
        d = day0 + timedelta(days=i)
        slug = f"{d.day:02d}-{MONTH_SLUG[d.month - 1]}"
        urls += [f"{base}{slug}/concerts/", f"{base}{slug}/"]
    urls.append("https://www.afisha.ru/novosibirsk/sports/")
    return urls


def page_day_of(url, day0):
    """Для адреса вида /events/28-noyabrya/ вернуть эту дату, иначе None."""
    m = re.search(r"/events/(\d{2})-([a-z]+)/", url)
    if not m or m.group(2) not in MONTH_SLUG:
        return None
    return make_dt(m.group(1), MON.split("|")[MONTH_SLUG.index(m.group(2))], None, 12, 0, day0)


def parse_when(text, day0):
    """Первая дата вида '27 ноября в 20:00' -> [(datetime, время_известно)].
    Диапазоны 'до 27 декабря' пропускаем."""
    low = text.lower()
    for m in WHEN_RE.finditer(low):
        if re.search(r"до\s*$", low[max(0, m.start() - 4):m.start()]):
            continue
        hh = int(m["hh"]) if m["hh"] else None
        res = []
        for d in re.findall(r"\d{1,2}", m["days"]):
            start = make_dt(d, m["mon"], m["year"], hh if hh is not None else 12,
                            int(m["mm"]) if m["mm"] else 0, day0)
            if start:
                res.append((start, hh is not None))
        if res:
            return res
    return []


def parse_afisha(html_text, day0, url=""):
    """Ищем ссылки на площадки; от каждой поднимаемся к карточке, где есть ссылка на событие."""
    soup = BeautifulSoup(html_text, "html.parser")
    page_day = page_day_of(url, day0)
    tm = re.search(r"Показать еще\s+\d+\s+из\s+(\d+)", soup.get_text(" ", strip=True))
    total = int(tm.group(1)) if tm else None
    events, matched, seen = [], 0, set()
    for va in soup.find_all("a", href=True):
        venue = va.get_text(" ", strip=True)
        if not venue or not VENUE_PATH.match(path_of(va["href"])):
            continue
        card, title_a = va.parent, None
        for _ in range(7):
            if card is None:
                break
            for a in card.find_all("a", href=True):
                label = a.get_text(" ", strip=True)
                if label and not PRICE_RE.search(label) and EVENT_PATH.match(path_of(a["href"])):
                    title_a = a
                    break
            if title_a:
                break
            card = card.parent
        if not title_a:
            continue
        href = title_a["href"]
        key = (path_of(href), venue, card.get_text(" ", strip=True)[:200])
        if key in seen:
            continue
        seen.add(key)
        matched += 1
        section = EVENT_PATH.match(path_of(href)).group(1)
        if section in SKIP_SECTIONS:
            continue
        url = href if href.startswith("http") else "https://www.afisha.ru" + path_of(href)
        ctext = card.get_text(" ", strip=True)
        whens = parse_when(ctext, day0)
        if not whens and page_day:  # на странице дня могут писать только «в 20:00»
            low = ctext.lower()
            tm2 = re.search(r"\bв\s+(\d{1,2}):(\d{2})\b", low)
            if tm2 and not re.search(r"до\s+\d{1,2}\s+(?:" + MON + ")", low):
                whens = [(page_day.replace(hour=int(tm2[1]), minute=int(tm2[2])), True)]
        for start, known in whens:
            events.append(mk("Афиша.ру", title_a.get_text(" ", strip=True), venue, start, None,
                             url, "", time_known=known, hint=SECTION_KIND.get(section)))
    return events, matched, total


def fetch_afisha(day0, win_end):
    return fetch_pages("Афиша", afisha_urls(day0), parse_afisha, day0, win_end,
                       hint="/concert/")


# ───────────────────────────────── КАССЫ.РУ ────────────────────────────────

KASSY_EVENT_PATH = re.compile(r"^/events/([a-z0-9\-]+)/\d+-\d+/?$")      # /events/koncerty-i-shou/3-71802409/
KASSY_VENUE_PATH = re.compile(r"^/venue/[a-z0-9\-]+-\d+/?$")             # /venue/lokomotiv-arena-205/ (без зала)
KASSY_DATE_RE = re.compile(r"(\d{1,2})\s+(" + MON + r")\s+(\d{4})\s+(\d{1,2}):(\d{2})")


def parse_kassy(html_text, day0, url=""):
    """Ищем ссылки на события; от каждой поднимаемся к карточке, где есть площадка и дата."""
    soup = BeautifulSoup(html_text, "html.parser")
    events, matched, seen = [], 0, set()
    for ta in soup.find_all("a", href=True):
        m = KASSY_EVENT_PATH.match(path_of(ta["href"]))
        title = ta.get_text(" ", strip=True)
        if not m or not title or title.lower() == "купить":
            continue
        card, va, dm = ta.parent, None, None
        for _ in range(7):
            if card is None:
                break
            va = next((a for a in card.find_all("a", href=True)
                       if a.get_text(strip=True) and KASSY_VENUE_PATH.match(path_of(a["href"]))), None)
            dm = KASSY_DATE_RE.search(card.get_text(" ", strip=True))
            if va and dm:
                break
            card = card.parent
        if not (va and dm):
            continue
        key = (path_of(ta["href"]), dm.group(0))
        if key in seen:
            continue
        seen.add(key)
        matched += 1
        hint = KASSY_CATS.get(m.group(1))
        if not hint:
            continue
        start = make_dt(dm.group(1), dm.group(2), dm.group(3), int(dm.group(4)), int(dm.group(5)), day0)
        if start:
            events.append(mk("Кассы.ру", title, va.get_text(" ", strip=True), start, None,
                             "https://nsk.kassy.ru" + path_of(ta["href"]), "", hint=hint))
    return events, matched, None


def fetch_kassy(day0, win_end):
    base = "https://nsk.kassy.ru"
    return fetch_pages("Кассы", [f"{base}/", f"{base}/events/range-today/",
                                 f"{base}/events/sport/"],
                       parse_kassy, day0, win_end, hint="/venue/")


# ────────────────────── ВОЛЕЙБОЛЬНЫЙ «ЛОКОМОТИВ» (сайт клуба) ──────────────────

# Блок «Календарь игр»: город / турнир / «29 ноября 2026» / «19:00»
LOKO_RE = re.compile(
    r"(?m)^(?P<city>[^\n§\[]+)\n(?P<tour>(?:Чемпионат|Кубок|Суперкубок|Спартакиада|Лига)[^\n]*)\n"
    r"(?P<day>\d{1,2})\s+(?P<mon>" + MON + r")\s+(?P<year>\d{4})"
    r"(?:\n(?P<hh>\d{1,2}):(?P<mm>\d{2}))?$")


def parse_loko(html_text, day0, url=""):
    text = flatten(html_text, imgs=True)
    if "Календарь игр" not in text:
        raise RuntimeError("Локомотив: на странице нет блока «Календарь игр» (формат мог измениться)")
    events, matched, prev_end = [], 0, 0
    for m in LOKO_RE.finditer(text):
        matched += 1
        segment = text[prev_end:m.start()]
        prev_end = m.end()
        if m["city"].strip() != "Новосибирск":
            continue  # выезд
        slugs = [s for s in re.findall(r"§([a-z0-9\-]+)§", segment) if s != "lokomotiv"]
        opp = LOKO_OPP.get(slugs[-1], slugs[-1]) if slugs else "соперник"
        hh = int(m["hh"]) if m["hh"] else None
        start = make_dt(m["day"], m["mon"], m["year"], hh if hh is not None else 12,
                        int(m["mm"]) if m["mm"] else 0, day0)
        if start:
            events.append(mk("Локомотив", f"Волейбол: Локомотив — {opp}", "Локомотив-Арена",
                             start, None, "https://www.lokovolley.com/", m["tour"],
                             time_known=hh is not None, hint="матч"))
    return events, matched, None


def fetch_loko(day0, win_end):
    return fetch_pages("Локомотив", ["https://www.lokovolley.com/"], parse_loko,
                       day0, win_end, need_cards=False)


# ─────────────────────────── ЭКСПОЦЕНТР (novosibexpo.ru) ──────────────────────

EXPO_BASE = "https://www.novosibexpo.ru"
EXPO_SKIP = ("/category/", "/archive", "/index", "/events.html", "/registration", "/visitors/")
EXPO_RANGE_NUM = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})\s*[-–—]\s*(\d{1,2})\.(\d{1,2})\.(\d{4})")
EXPO_NUM = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
EXPO_RU = re.compile(r"(\d{1,2})(?:\s*[-–—]\s*(\d{1,2}))?\s+(" + MON + r")(?:\s+(\d{4}))?")


def expo_range(text, day0):
    """Даты события в тексте карточки -> (первый день, последний день, найденный текст) или None."""
    try:
        m = EXPO_RANGE_NUM.search(text)
        if m:
            return (datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=NSK),
                    datetime(int(m[6]), int(m[5]), int(m[4]), tzinfo=NSK), m.group(0))
        m = EXPO_NUM.search(text)
        if m:
            a = datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=NSK)
            return a, a, m.group(0)
        m = EXPO_RU.search(text.lower())
        if m:
            a = make_dt(m[1], m[3], m[4], 10, 0, day0)
            b = make_dt(m[2] or m[1], m[3], m[4], 10, 0, day0)
            if a and b:
                return a, b, m.group(0)
    except ValueError:
        pass
    return None


def expo_event_link(a):
    """(адрес, название), если ссылка похожа на карточку события Экспоцентра, иначе None."""
    p = path_of(a["href"])
    title = a.get_text(" ", strip=True)
    if (p.startswith("/calendar/") and p.endswith(".html") and len(title) >= 8
            and not any(s in p for s in EXPO_SKIP)):
        return p, title
    return None


def parse_expo(html_text, day0, url=""):
    """Ссылки вида /calendar/....html -> события; даты ищем в тексте карточки."""
    soup = BeautifulSoup(html_text, "html.parser")
    hint = "концерт" if "koncerti" in url else "выставка"
    events, matched, seen, samples = [], 0, set(), []
    for a in soup.find_all("a", href=True):
        link = expo_event_link(a)
        if not link or link[0] in seen:
            continue
        p, title = link
        seen.add(p)
        card, rng = a.parent, None
        for _ in range(4):
            if card is None:
                break
            neighbours = {l[0] for x in card.find_all("a", href=True) if (l := expo_event_link(x))}
            if len(neighbours) > 1:  # захватили соседние карточки - чужую дату не берём
                break
            rng = expo_range(card.get_text(" ", strip=True), day0)
            if rng:
                break
            card = card.parent
        matched += 1
        if len(samples) < 6:
            samples.append(f"{title[:40]} | {rng[2] if rng else 'дата не найдена'}")
        if not rng:
            continue
        d1, d2 = rng[0].date(), rng[1].date()
        if d2 < d1 or (d2 - d1).days > 14:
            d2 = d1
        d = d1
        while d <= d2:
            start = datetime(d.year, d.month, d.day, 10, 0, tzinfo=NSK)
            if day0 <= start < day0 + timedelta(days=2):
                events.append(mk("Экспоцентр", title, "Новосибирск Экспоцентр", start, None,
                                 EXPO_BASE + p, "", time_known=False, level="medium", hint=hint))
            d += timedelta(days=1)
    if MANUAL_RUN:
        DIAG.append(f"Экспоцентр {path_of(url)} - примеры: " + ("; ".join(samples) or "ссылок на события не нашёл"))
        if matched == 0:
            DIAG.append("  ↳ текст страницы: " + soup.get_text(" | ", strip=True)[:500])
    return events, matched, None


def fetch_expo(day0, win_end):
    return fetch_pages("Экспоцентр", [f"{EXPO_BASE}/calendar/events.html",
                                      f"{EXPO_BASE}/calendar/category/koncerti_i_show.html"],
                       parse_expo, day0, win_end, need_cards=False)


# ─────────────────────────────── ХК «СИБИРЬ» (hcsibir.ru) ───────────────────────

# Команды КХЛ (как они подписаны на сайте клуба); длинные названия раньше коротких
HC_TEAMS = ["Металлург Мг", "Салават Юлаев", "Динамо Мн", "Динамо М", "Ак Барс", "ХК Сочи",
            "Северсталь", "Автомобилист", "Нефтехимик", "Авангард", "Адмирал", "Драконы",
            "Локомотив", "Спартак", "Торпедо", "Трактор", "Барыс", "ЦСКА", "Амур", "Лада", "СКА"]
# Карточка будущего домашнего матча на главной в «плоском» тексте:
# «Новосибирск, «Сибирь-Арена» Сибирь Новосибирск 30 ноября 30 НОЯ 19:30 ... Металлург Мг Магнитогорск»
HC_RE = re.compile(
    r"Новосибирск,\s*«Сибирь-Арена»\s+Сибирь\s+Новосибирск\s+(\d{1,2})\s+(" + MON + r")"
    r"\s+\d{1,2}\s+[А-ЯЁ]{3}\s+(\d{1,2}):(\d{2})(.{0,600}?)(?=Купить билет|\[\]\((?:https?://hcsibir\.ru)?/championship/|Новосибирск,\s*«|$)",
    re.S)


def parse_hc(html_text, day0, url=""):
    text = flatten(html_text, sep=" ")
    events, matched = [], 0
    for m in HC_RE.finditer(text):
        matched += 1
        rest = re.sub(r"\[[^\]]*\]\([^)]*\)", " ", m.group(5))
        found = [(rest.find(t), -len(t), t) for t in HC_TEAMS if t in rest]
        opp = min(found)[2] if found else "соперник"
        start = make_dt(m.group(1), m.group(2), None, int(m.group(3)), int(m.group(4)), day0)
        if start:
            events.append(mk("ХК Сибирь", f"Хоккей КХЛ: Сибирь — {opp}", "Сибирь-Арена", start,
                             None, "https://hcsibir.ru/tickets/", "", hint="хоккей"))
    if MANUAL_RUN:
        DIAG.append("ХК Сибирь, ближайшие домашние матчи на главной: " + (
            "; ".join(f"{e['start']:%d.%m %H:%M} {e['title'].replace('Хоккей КХЛ: ', '')}" for e in events) or "не нашёл"))
    return events, matched, None


def fetch_hc(day0, win_end):
    return fetch_pages("ХК Сибирь", ["https://hcsibir.ru/"], parse_hc, day0, win_end,
                       need_cards=False, hint="Сибирь-Арена")


# ──────────────────────────── ДРУГИЕ ИСТОЧНИКИ ─────────────────────────────

def fetch_tg(day0):
    if not TG_CHANNELS:
        return []
    out = []
    for ch in TG_CHANNELS:
        r = requests.get(f"https://t.me/s/{ch}", headers=UA, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"t.me/s/{ch}: HTTP {r.status_code}")
        soup = BeautifulSoup(r.text, "html.parser")
        for m in soup.select("div.tgme_widget_message"):
            body = m.select_one(".tgme_widget_message_text")
            post = m.get("data-post")
            if not body or not post:
                continue
            text = body.get_text(" ", strip=True)
            low = text.lower()
            for i, word in ((0, "сегодня"), (1, "завтра")):
                day = day0 + timedelta(days=i)
                if day.strftime("%d.%m") in low or word in low:
                    tm = TIME_RE.search(text)
                    start = day.replace(hour=int(tm[1]) if tm else 12,
                                        minute=int(tm[2]) if tm else 0)
                    out.append(mk("Telegram", text[:100], "", start, None,
                                  f"https://t.me/{post}", text, time_known=bool(tm)))
                    break
    return out


def fetch_manual():
    """Ручные события из manual.json (например, домашние матчи из расписания клуба)."""
    p = Path("manual.json")
    if not p.exists():
        return []
    out = []
    for m in json.loads(p.read_text(encoding="utf-8")):
        start = datetime.strptime(f"{m['date']} {m.get('time', '19:00')}",
                                  "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        end = None
        if m.get("end"):
            end = datetime.strptime(f"{m['date']} {m['end']}",
                                    "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        out.append(mk("manual", m.get("title", ""), m.get("place", ""), start, end,
                      m.get("url", ""), "", level=m.get("level", "high")))
    return out


# ───────────────────────────────── ФИЛЬТР ──────────────────────────────────

def norm(s):
    """Строчные буквы, дефисы с пробелами вокруг схлопнуты: «Сибирь - Арена» -> «сибирь-арена»."""
    return re.sub(r"\s*[-–]\s*", "-", s.lower())


def detect_kind(ev):
    title = ev["title"].lower()
    text = ev["text"][:300].lower()
    for name, words in KINDS:
        if any(w in title or w in text for w in words):
            return name
    return ev.get("hint") or "событие"


def classify(ev):
    """Возвращает ((тип, уровень), '') или (None, причина отказа)."""
    title = ev["title"].lower()
    if ev["src"] != "Экспоцентр" and any(w in title for w in EXCLUDE):
        return None, "исключено"
    level = ev["level"]
    if not level:
        hay = norm(ev["place"]) or norm(f"{title} {ev['text'][:200]}")
        if any(v in hay for v in HIGH_VENUES):
            level = "high"
        elif any(v in hay for v in MEDIUM_VENUES):
            level = "medium"
    if not level:
        return None, "площадка не в списке"
    kind = detect_kind(ev)
    if kind == "событие" and level == "medium":
        return None, "тип не подходит"
    return (kind, level), ""


def norm_title(s):
    return re.sub(r"[^0-9a-zа-яё]+", "", s.lower())


def same_event(a, b):
    """Одно и то же событие из разных источников: то же время начала и похожее название."""
    if a["start"] != b["start"]:
        return False
    ta, tb = norm_title(a["title"]), norm_title(b["title"])
    if not ta or not tb:
        return False
    return ta == tb or ta in tb or tb in ta or difflib.SequenceMatcher(None, ta, tb).ratio() >= 0.8


def estimate_end(ev):
    if ev["end"]:
        return ev["end"], False
    return ev["start"] + timedelta(minutes=DURATION[ev["kind"]]), True


# ───────────────────────────────── ОТПРАВКА ────────────────────────────────

def fmt_event(ev):
    end, est = estimate_end(ev)
    out_to = end + timedelta(minutes=EXIT_WINDOW_MIN)
    title = html.escape(ev["title"][:100])
    place = html.escape(ev["place"]) if ev["place"] else "площадка не указана"
    t = f"{ev['start']:%H:%M}" + ("" if ev["time_known"] else " (время уточнить)")
    level = "🔥 Спрос: высокий" if ev["level"] == "high" else "🟡 Спрос: средний"
    lines = [
        f"{EMOJI[ev['kind']]} <b>{title}</b>",
        f"🕒 {t} · 📍 {place}",
        f"🚕 разъезд ≈ {end:%H:%M}–{out_to:%H:%M}" + (" (оценка)" if est else ""),
        level,
    ]
    if ev["url"]:
        lines.append(f'<a href="{html.escape(ev["url"], quote=True)}">ссылка</a>')
    return "\n".join(lines)


def split_blocks(blocks, limit=3800):
    pieces = []
    for b in blocks:  # блок длиннее лимита режем по строкам, иначе Telegram его не примет
        while len(b) > limit:
            cut = b.rfind("\n", 0, limit)
            cut = cut if cut > limit // 2 else limit
            pieces.append(b[:cut])
            b = b[cut:].lstrip("\n")
        pieces.append(b)
    chunks, cur = [], ""
    for b in pieces:
        if cur and len(cur) + len(b) + 2 > limit:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n\n{b}" if cur else b
    if cur:
        chunks.append(cur)
    return chunks


def tg_post(text, html_mode=True):
    payload = {"chat_id": TG_CHAT_ID, "text": text, "disable_web_page_preview": True}
    if html_mode:
        payload["parse_mode"] = "HTML"
    return requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                         json=payload, timeout=30)


def send(blocks):
    """Шлёт части по очереди. Если Telegram не принял разметку - повторяет простым текстом.
    Сбой одной части не мешает отправить остальные; об ошибках сообщает в конце."""
    failures = []
    for chunk in split_blocks(blocks):
        if DRY_RUN:
            print(chunk, "\n" + "-" * 40)
            continue
        try:
            r = tg_post(chunk)
            if not r.ok:
                plain = re.sub(r'<a href="([^"]*)">([^<]*)</a>', r"\2: \1", chunk)
                plain = html.unescape(re.sub(r"<[^>]+>", "", plain))[:4000]
                r = tg_post(plain, html_mode=False)
            if not r.ok:
                failures.append(f"HTTP {r.status_code} {r.text[:150]}")
        except requests.RequestException:
            failures.append("сетевая ошибка")
    if failures:
        raise RuntimeError("Telegram: " + "; ".join(failures))


# ────────────────────────────────── ГЛАВНОЕ ────────────────────────────────

def main():
    if not DRY_RUN and not (TG_TOKEN and TG_CHAT_ID):
        sys.exit("Не заданы секреты TG_TOKEN и TG_CHAT_ID")

    now = datetime.now(NSK)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    win_end = day0 + timedelta(days=2)
    today, tomorrow = day0.date(), (day0 + timedelta(days=1)).date()

    raw, errors = [], []
    sources = [("Афиша.ру", lambda: fetch_afisha(day0, win_end)),
               ("Кассы.ру", lambda: fetch_kassy(day0, win_end)),
               ("Локомотив", lambda: fetch_loko(day0, win_end)),
               ("Экспоцентр", lambda: fetch_expo(day0, win_end)),
               ("ХК Сибирь", lambda: fetch_hc(day0, win_end)),
               ("Telegram", lambda: fetch_tg(day0)),
               ("manual.json", fetch_manual)]
    for name, fn in sources:
        try:
            raw += fn()
        except Exception as ex:  # один упавший источник не должен ронять остальные
            errors.append(f"{name}: {ex}")

    events, rejected, uniq = [], [], []
    for ev in raw:
        if not (day0 <= ev["start"] < win_end):
            continue
        if any(same_event(ev, u) for u in uniq):
            continue
        uniq.append(ev)
        res, why = classify(ev)
        if res is None:
            if why == "площадка не в списке" and detect_kind(ev) != "событие":
                rejected.append(f"{ev['title'][:60]} — {ev['place'] or '?'}")
            continue
        ev["kind"], ev["level"] = res
        events.append(ev)
    events.sort(key=lambda e: e["start"])

    if MODE == "evening":
        events = [e for e in events if e["start"].date() == today and
                  estimate_end(e)[0] + timedelta(minutes=EXIT_WINDOW_MIN) > now]
        if events:
            send(["🌆 <b>Сегодня вечером</b>"] + [fmt_event(e) for e in events])
    else:
        blocks = ["🚕 <b>Спрос на сегодня и завтра</b>"]
        for label, d in (("Сегодня", today), ("Завтра", tomorrow)):
            items = [e for e in events if e["start"].date() == d]
            if items:
                blocks.append(f"📅 <b>{label}, {d:%d.%m}</b>")
                blocks += [fmt_event(e) for e in items]
        if not events:
            blocks.append("Крупных событий не нашёл.")
        if errors:
            blocks.append("⚠️ Часть источников не ответила, данные неполные:\n" +
                          html.escape("\n".join(errors)))
        send(blocks)

    if MANUAL_RUN:  # диагностика только при ручном запуске
        per_src = {}
        for ev in uniq:
            per_src[ev["src"]] = per_src.get(ev["src"], 0) + 1
        per_src_txt = ", ".join(f"{k}: {v}" for k, v in per_src.items()) or "ничего"
        diag = ["ℹ️ <b>Диагностика (ручной запуск)</b>",
                f"Уникальных событий на сегодня-завтра: {len(uniq)} ({html.escape(per_src_txt)})",
                f"Прошли фильтр: {len(events)}"]
        if DIAG:
            diag.append("Страницы источников:\n" + html.escape("\n".join(DIAG)))
        sample = uniq[:8]
        if sample:
            diag.append("Как разобраны первые карточки:\n" + html.escape("\n".join(
                f"• {e['src']}: {e['title'][:34]} | {e['place'][:22]} | {e['start']:%d.%m %H:%M}"
                for e in sample)))
        if rejected:
            diag.append("Похожи на матчи/концерты, но площадки нет в списке "
                        "(добавь в HIGH_VENUES / MEDIUM_VENUES):\n" +
                        html.escape("\n".join("• " + r for r in rejected[:10])))
        if errors:
            diag.append("Ошибки:\n" + html.escape("\n".join(errors)))
        send(diag)

    if errors:
        print("\n".join(errors), file=sys.stderr)
        sys.exit(1)  # GitHub пришлёт письмо о падении


if __name__ == "__main__":
    main()#!/usr/bin/env python3
"""Агент для таксиста: матчи, концерты и массовые события в Новосибирске
на сегодня и завтра -> личное сообщение в Telegram.

Источники: Афиша.ру, Кассы.ру (nsk.kassy.ru), сайт ВК «Локомотив» (домашние
матчи), публичные Telegram-каналы (по желанию), ручной файл manual.json.
Спектакли, детские и прочая «мелочь» отбрасываются.

Режимы (переменная MODE):
  morning - дайджест на сегодня и завтра (по умолчанию)
  evening - только сегодняшний вечер, молчит, если нечего показать
"""
import difflib
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# ───────────────────────── НАСТРОЙКИ (правь здесь) ─────────────────────────

# Площадки, где событие даёт ВЫСОКИЙ спрос (подстрока, строчными буквами;
# дефисы с пробелами вокруг при сравнении схлопываются: «Сибирь - Арена» = «сибирь-арена»)
HIGH_VENUES = [
    "сибирь-арена", "сибирь арена", "ледовый дворец", "экспоцентр",
    "центральный стадион", "спартак",
]
# Площадки со СРЕДНИМ спросом
# (Мелкие залы вроде филармонии, ДК Горького, ДК Октябрьской революции убраны: их можно вернуть сюда.)
MEDIUM_VENUES = [
    "железнодорожников", "центральный парк", "площадь ленина",
    "локомотив-арена", "маяковского",
]
# Публичные Telegram-каналы с афишей города (имя без @). Пусто = не используем.
TG_CHANNELS = []

# Слова в названии, по которым событие выбрасываем
EXCLUDE = ["мастер-класс", "лекци", "экскурси", "выставк", "кинопоказ",
           "воркшоп", "квиз", "спектакл", "конкурс", "детск", "школ", "студи",
           "отчётн", "отчетн", "иммерсион"]
# Разделы Афиши (первая часть ссылки), которые не берём
SKIP_SECTIONS = {"exhibition", "excursion", "movie", "cinema", "museum",
                 "performance", "musical", "kids"}
# Подсказка типа события по разделу Афиши
SECTION_KIND = {"concert": "концерт", "standup": "шоу", "sport": "матч",
                "sports": "матч", "festival": "праздник"}
# Разделы Кассы.ру, которые берём (остальное - театр, детские, музеи... - мимо)
KASSY_CATS = {"koncerty-i-shou": "концерт", "sport": "матч", "filarmoniya": "концерт"}

# Тип события: (название, ключевые слова)
KINDS = [
    ("хоккей", ["хоккей", "кхл", "хк сибирь", "хк «сибирь»"]),
    ("футбол", ["футбол"]),
    ("баскетбол", ["баскетбол"]),
    ("матч", ["матч", "волейбол", "гандбол", "регби", "турнир", "кубок",
              "чемпионат", "бокс", "мма", "единоборств"]),
    ("концерт", ["концерт", "гастроли", "оркестр", "выступление", "тур "]),
    ("шоу", ["шоу", "представление", "цирк", "стендап", "стенд-ап"]),
    ("праздник", ["фестиваль", "ярмарка", "праздник", "масленица", "салют",
                  "день города", "ёлк", "елк", "новогодн"]),
    ("выставка", ["выставк", "форум", "конгресс"]),
]
# Примерная длительность в минутах (для оценки времени разъезда)
DURATION = {"хоккей": 150, "футбол": 120, "баскетбол": 120, "матч": 120,
            "концерт": 130, "шоу": 120, "праздник": 180, "выставка": 480, "событие": 120}
EMOJI = {"хоккей": "🏒", "футбол": "⚽", "баскетбол": "🏀", "матч": "🏆",
         "концерт": "🎤", "шоу": "🎭", "праздник": "🎉", "выставка": "🏛️", "событие": "📍"}
EXIT_WINDOW_MIN = 60  # сколько минут после конца события считаем «разъездом»

# Названия соперников волейбольного «Локомотива» по имени картинки на сайте клуба
LOKO_OPP = {
    "belogore": "Белогорье", "dinamo": "Динамо", "zenit": "Зенит (СПб)",
    "zenit-kazan": "Зенит-Казань", "kuzbass": "Кузбасс", "nova": "Нова",
    "dinamo-lo": "Динамо-ЛО", "iaroslavich": "Ярославич", "gorkii": "Горький",
    "fakel-iamal": "Факел Ямал", "gazprom-iugra": "Газпром-Югра",
    "dinamo-ural": "Динамо-Урал", "orenburzhe": "Оренбуржье", "mgtu": "МГТУ",
}

# ──────────────────────────────── ТЕХНИЧЕСКОЕ ───────────────────────────────

NSK = timezone(timedelta(hours=7))  # Новосибирск, без перехода на летнее время
TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")
MODE = os.environ.get("MODE", "morning")
DRY_RUN = os.environ.get("DRY_RUN") == "1"
MANUAL_RUN = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "ru-RU,ru;q=0.9",
}
TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
DIAG = []  # строки диагностики по страницам источников

MON = "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
MONTHS = {m: i + 1 for i, m in enumerate(MON.split("|"))}
MONTH_SLUG = ["yanvarya", "fevralya", "marta", "aprelya", "maya", "iyunya",
              "iyulya", "avgusta", "sentyabrya", "oktyabrya", "noyabrya", "dekabrya"]


def mk(src, title, place, start, end=None, url="", text="",
       time_known=True, level=None, hint=None):
    return {"src": src, "title": (title or "").strip(), "place": (place or "").strip(),
            "start": start, "end": end, "url": url or "", "text": text or "",
            "time_known": time_known, "level": level, "hint": hint}


def flatten(html_text, sep="\n", imgs=False):
    """HTML -> текст, где каждая ссылка превращена в [текст](адрес).
    imgs=True: картинки с alt превращаются в §alt§."""
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    if imgs:
        for img in list(soup.find_all("img", alt=True)):
            try:
                img.replace_with(f"§{img['alt']}§")
            except ValueError:
                continue
    for a in list(soup.find_all("a", href=True)):
        label = a.get_text(" ", strip=True).replace("\n", " ")
        try:
            a.replace_with(f"[{label}]({a['href']})")
        except ValueError:
            continue
    return soup.get_text(sep, strip=True)


def make_dt(day, mon_name, year, hh, mm, day0):
    """Дата из кусочков; без года - ближайший подходящий. None, если дата кривая."""
    try:
        y = int(year) if year else day0.year
        start = datetime(y, MONTHS[mon_name], int(day), hh, mm, tzinfo=NSK)
        if not year and start < day0 - timedelta(days=60):
            start = start.replace(year=y + 1)
        return start
    except (ValueError, KeyError):
        return None


def fetch_pages(label, urls, parse, day0, win_end, need_cards=True, hint=None):
    """Скачивает страницы, разбирает parse(html, day0) -> (события, карточек, всего)."""
    out, ok_pages, matched_total, hinted = [], 0, 0, False
    for i, url in enumerate(urls):
        if i:
            time.sleep(1)
        path = re.sub(r"^https?://[^/]+", "", url) or "/"
        try:
            r = requests.get(url, headers=UA, timeout=30)
        except requests.RequestException as ex:
            DIAG.append(f"{label} {path}: нет соединения ({type(ex).__name__})")
            continue
        if r.status_code != 200:
            DIAG.append(f"{label} {path}: HTTP {r.status_code}")
            continue
        ok_pages += 1
        evs, matched, total = parse(r.text, day0, url)
        matched_total += matched
        if matched == 0 and hint and not hinted:  # покажем, что реально лежит на странице
            idx = r.text.find(hint)
            if idx >= 0:
                hinted = True
                DIAG.append("  ↳ фрагмент страницы: " +
                            re.sub(r"\s+", " ", r.text[max(0, idx - 150):idx + 750]))
        in_win = [e for e in evs if day0 <= e["start"] < win_end]
        out += in_win
        DIAG.append(f"{label} {path}: карточек {matched}" +
                    (f" (всего на сайте {total})" if total else "") +
                    f", в окне {len(in_win)}")
    if ok_pages == 0:
        raise RuntimeError(f"{label}: ни одна страница не открылась")
    if need_cards and matched_total == 0:
        raise RuntimeError(f"{label}: страницы открылись, но карточек событий не найдено "
                           "(формат сайта мог измениться)")
    return out


# ───────────────────────────────── АФИША.РУ ────────────────────────────────

def path_of(href):
    """Адрес без домена, параметров и якоря: '/concert/x-1/'."""
    return re.sub(r"^https?://[^/]+", "", href).split("?")[0].split("#")[0]


EVENT_PATH = re.compile(r"^/(?!novosibirsk/)([a-z_\-]+)/[a-z0-9_\-]+-\d+/?$")  # /concert/nazvanie-123/
VENUE_PATH = re.compile(r"^/novosibirsk/[a-z_\-]+/[a-z0-9_\-]+-\d+/?$")       # /novosibirsk/sportbuilding/arena-55/
PRICE_RE = re.compile(r"₽|^от\s|^билет", re.I)
WHEN_RE = re.compile(
    r"(?P<days>\d{1,2}(?:\s*(?:,|и)\s*\d{1,2})*)\s+(?P<mon>" + MON + r")"
    r"(?:\s+(?P<year>\d{4}))?(?:\s+в\s+(?P<hh>\d{1,2}):(?P<mm>\d{2}))?")


def afisha_urls(day0):
    base = "https://www.afisha.ru/novosibirsk/events/"
    urls = []
    for i in (0, 1):
        d = day0 + timedelta(days=i)
        slug = f"{d.day:02d}-{MONTH_SLUG[d.month - 1]}"
        urls += [f"{base}{slug}/concerts/", f"{base}{slug}/"]
    urls.append("https://www.afisha.ru/novosibirsk/sports/")
    return urls


def page_day_of(url, day0):
    """Для адреса вида /events/28-noyabrya/ вернуть эту дату, иначе None."""
    m = re.search(r"/events/(\d{2})-([a-z]+)/", url)
    if not m or m.group(2) not in MONTH_SLUG:
        return None
    return make_dt(m.group(1), MON.split("|")[MONTH_SLUG.index(m.group(2))], None, 12, 0, day0)


def parse_when(text, day0):
    """Первая дата вида '27 ноября в 20:00' -> [(datetime, время_известно)].
    Диапазоны 'до 27 декабря' пропускаем."""
    low = text.lower()
    for m in WHEN_RE.finditer(low):
        if re.search(r"до\s*$", low[max(0, m.start() - 4):m.start()]):
            continue
        hh = int(m["hh"]) if m["hh"] else None
        res = []
        for d in re.findall(r"\d{1,2}", m["days"]):
            start = make_dt(d, m["mon"], m["year"], hh if hh is not None else 12,
                            int(m["mm"]) if m["mm"] else 0, day0)
            if start:
                res.append((start, hh is not None))
        if res:
            return res
    return []


def parse_afisha(html_text, day0, url=""):
    """Ищем ссылки на площадки; от каждой поднимаемся к карточке, где есть ссылка на событие."""
    soup = BeautifulSoup(html_text, "html.parser")
    page_day = page_day_of(url, day0)
    tm = re.search(r"Показать еще\s+\d+\s+из\s+(\d+)", soup.get_text(" ", strip=True))
    total = int(tm.group(1)) if tm else None
    events, matched, seen = [], 0, set()
    for va in soup.find_all("a", href=True):
        venue = va.get_text(" ", strip=True)
        if not venue or not VENUE_PATH.match(path_of(va["href"])):
            continue
        card, title_a = va.parent, None
        for _ in range(7):
            if card is None:
                break
            for a in card.find_all("a", href=True):
                label = a.get_text(" ", strip=True)
                if label and not PRICE_RE.search(label) and EVENT_PATH.match(path_of(a["href"])):
                    title_a = a
                    break
            if title_a:
                break
            card = card.parent
        if not title_a:
            continue
        href = title_a["href"]
        key = (path_of(href), venue, card.get_text(" ", strip=True)[:200])
        if key in seen:
            continue
        seen.add(key)
        matched += 1
        section = EVENT_PATH.match(path_of(href)).group(1)
        if section in SKIP_SECTIONS:
            continue
        url = href if href.startswith("http") else "https://www.afisha.ru" + path_of(href)
        ctext = card.get_text(" ", strip=True)
        whens = parse_when(ctext, day0)
        if not whens and page_day:  # на странице дня могут писать только «в 20:00»
            low = ctext.lower()
            tm2 = re.search(r"\bв\s+(\d{1,2}):(\d{2})\b", low)
            if tm2 and not re.search(r"до\s+\d{1,2}\s+(?:" + MON + ")", low):
                whens = [(page_day.replace(hour=int(tm2[1]), minute=int(tm2[2])), True)]
        for start, known in whens:
            events.append(mk("Афиша.ру", title_a.get_text(" ", strip=True), venue, start, None,
                             url, "", time_known=known, hint=SECTION_KIND.get(section)))
    return events, matched, total


def fetch_afisha(day0, win_end):
    return fetch_pages("Афиша", afisha_urls(day0), parse_afisha, day0, win_end,
                       hint="/concert/")


# ───────────────────────────────── КАССЫ.РУ ────────────────────────────────

KASSY_EVENT_PATH = re.compile(r"^/events/([a-z0-9\-]+)/\d+-\d+/?$")      # /events/koncerty-i-shou/3-71802409/
KASSY_VENUE_PATH = re.compile(r"^/venue/[a-z0-9\-]+-\d+/?$")             # /venue/lokomotiv-arena-205/ (без зала)
KASSY_DATE_RE = re.compile(r"(\d{1,2})\s+(" + MON + r")\s+(\d{4})\s+(\d{1,2}):(\d{2})")


def parse_kassy(html_text, day0, url=""):
    """Ищем ссылки на события; от каждой поднимаемся к карточке, где есть площадка и дата."""
    soup = BeautifulSoup(html_text, "html.parser")
    events, matched, seen = [], 0, set()
    for ta in soup.find_all("a", href=True):
        m = KASSY_EVENT_PATH.match(path_of(ta["href"]))
        title = ta.get_text(" ", strip=True)
        if not m or not title or title.lower() == "купить":
            continue
        card, va, dm = ta.parent, None, None
        for _ in range(7):
            if card is None:
                break
            va = next((a for a in card.find_all("a", href=True)
                       if a.get_text(strip=True) and KASSY_VENUE_PATH.match(path_of(a["href"]))), None)
            dm = KASSY_DATE_RE.search(card.get_text(" ", strip=True))
            if va and dm:
                break
            card = card.parent
        if not (va and dm):
            continue
        key = (path_of(ta["href"]), dm.group(0))
        if key in seen:
            continue
        seen.add(key)
        matched += 1
        hint = KASSY_CATS.get(m.group(1))
        if not hint:
            continue
        start = make_dt(dm.group(1), dm.group(2), dm.group(3), int(dm.group(4)), int(dm.group(5)), day0)
        if start:
            events.append(mk("Кассы.ру", title, va.get_text(" ", strip=True), start, None,
                             "https://nsk.kassy.ru" + path_of(ta["href"]), "", hint=hint))
    return events, matched, None


def fetch_kassy(day0, win_end):
    base = "https://nsk.kassy.ru"
    return fetch_pages("Кассы", [f"{base}/", f"{base}/events/range-today/",
                                 f"{base}/events/sport/"],
                       parse_kassy, day0, win_end, hint="/venue/")


# ────────────────────── ВОЛЕЙБОЛЬНЫЙ «ЛОКОМОТИВ» (сайт клуба) ──────────────────

# Блок «Календарь игр»: город / турнир / «29 ноября 2026» / «19:00»
LOKO_RE = re.compile(
    r"(?m)^(?P<city>[^\n§\[]+)\n(?P<tour>(?:Чемпионат|Кубок|Суперкубок|Спартакиада|Лига)[^\n]*)\n"
    r"(?P<day>\d{1,2})\s+(?P<mon>" + MON + r")\s+(?P<year>\d{4})"
    r"(?:\n(?P<hh>\d{1,2}):(?P<mm>\d{2}))?$")


def parse_loko(html_text, day0, url=""):
    text = flatten(html_text, imgs=True)
    if "Календарь игр" not in text:
        raise RuntimeError("Локомотив: на странице нет блока «Календарь игр» (формат мог измениться)")
    events, matched, prev_end = [], 0, 0
    for m in LOKO_RE.finditer(text):
        matched += 1
        segment = text[prev_end:m.start()]
        prev_end = m.end()
        if m["city"].strip() != "Новосибирск":
            continue  # выезд
        slugs = [s for s in re.findall(r"§([a-z0-9\-]+)§", segment) if s != "lokomotiv"]
        opp = LOKO_OPP.get(slugs[-1], slugs[-1]) if slugs else "соперник"
        hh = int(m["hh"]) if m["hh"] else None
        start = make_dt(m["day"], m["mon"], m["year"], hh if hh is not None else 12,
                        int(m["mm"]) if m["mm"] else 0, day0)
        if start:
            events.append(mk("Локомотив", f"Волейбол: Локомотив — {opp}", "Локомотив-Арена",
                             start, None, "https://www.lokovolley.com/", m["tour"],
                             time_known=hh is not None, hint="матч"))
    return events, matched, None


def fetch_loko(day0, win_end):
    return fetch_pages("Локомотив", ["https://www.lokovolley.com/"], parse_loko,
                       day0, win_end, need_cards=False)


# ─────────────────────────── ЭКСПОЦЕНТР (novosibexpo.ru) ──────────────────────

EXPO_BASE = "https://www.novosibexpo.ru"
EXPO_SKIP = ("/category/", "/archive", "/index", "/events.html", "/registration", "/visitors/")
EXPO_RANGE_NUM = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})\s*[-–—]\s*(\d{1,2})\.(\d{1,2})\.(\d{4})")
EXPO_NUM = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
EXPO_RU = re.compile(r"(\d{1,2})(?:\s*[-–—]\s*(\d{1,2}))?\s+(" + MON + r")(?:\s+(\d{4}))?")


def expo_range(text, day0):
    """Даты события в тексте карточки -> (первый день, последний день, найденный текст) или None."""
    try:
        m = EXPO_RANGE_NUM.search(text)
        if m:
            return (datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=NSK),
                    datetime(int(m[6]), int(m[5]), int(m[4]), tzinfo=NSK), m.group(0))
        m = EXPO_NUM.search(text)
        if m:
            a = datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=NSK)
            return a, a, m.group(0)
        m = EXPO_RU.search(text.lower())
        if m:
            a = make_dt(m[1], m[3], m[4], 10, 0, day0)
            b = make_dt(m[2] or m[1], m[3], m[4], 10, 0, day0)
            if a and b:
                return a, b, m.group(0)
    except ValueError:
        pass
    return None


def expo_event_link(a):
    """(адрес, название), если ссылка похожа на карточку события Экспоцентра, иначе None."""
    p = path_of(a["href"])
    title = a.get_text(" ", strip=True)
    if (p.startswith("/calendar/") and p.endswith(".html") and len(title) >= 8
            and not any(s in p for s in EXPO_SKIP)):
        return p, title
    return None


def parse_expo(html_text, day0, url=""):
    """Ссылки вида /calendar/....html -> события; даты ищем в тексте карточки."""
    soup = BeautifulSoup(html_text, "html.parser")
    hint = "концерт" if "koncerti" in url else "выставка"
    events, matched, seen, samples = [], 0, set(), []
    for a in soup.find_all("a", href=True):
        link = expo_event_link(a)
        if not link or link[0] in seen:
            continue
        p, title = link
        seen.add(p)
        card, rng = a.parent, None
        for _ in range(4):
            if card is None:
                break
            neighbours = {l[0] for x in card.find_all("a", href=True) if (l := expo_event_link(x))}
            if len(neighbours) > 1:  # захватили соседние карточки - чужую дату не берём
                break
            rng = expo_range(card.get_text(" ", strip=True), day0)
            if rng:
                break
            card = card.parent
        matched += 1
        if len(samples) < 6:
            samples.append(f"{title[:40]} | {rng[2] if rng else 'дата не найдена'}")
        if not rng:
            continue
        d1, d2 = rng[0].date(), rng[1].date()
        if d2 < d1 or (d2 - d1).days > 14:
            d2 = d1
        d = d1
        while d <= d2:
            start = datetime(d.year, d.month, d.day, 10, 0, tzinfo=NSK)
            if day0 <= start < day0 + timedelta(days=2):
                events.append(mk("Экспоцентр", title, "Новосибирск Экспоцентр", start, None,
                                 EXPO_BASE + p, "", time_known=False, level="medium", hint=hint))
            d += timedelta(days=1)
    if MANUAL_RUN:
        DIAG.append(f"Экспоцентр {path_of(url)} - примеры: " + ("; ".join(samples) or "ссылок на события не нашёл"))
        if matched == 0:
            DIAG.append("  ↳ текст страницы: " + soup.get_text(" | ", strip=True)[:500])
    return events, matched, None


def fetch_expo(day0, win_end):
    return fetch_pages("Экспоцентр", [f"{EXPO_BASE}/calendar/events.html",
                                      f"{EXPO_BASE}/calendar/category/koncerti_i_show.html"],
                       parse_expo, day0, win_end, need_cards=False)


def fetch_hc_dump(day0, win_end):
    """Только ручной запуск: показывает, как устроена страница матчей ХК «Сибирь» (разбора пока нет)."""
    if not MANUAL_RUN:
        return []
    try:
        r = requests.get("https://hcsibir.ru/championship/?view=matches&self=Y", headers=UA, timeout=30)
    except requests.RequestException as ex:
        DIAG.append(f"ХК Сибирь: нет соединения ({type(ex).__name__})")
        return []
    if r.status_code != 200:
        DIAG.append(f"ХК Сибирь: HTTP {r.status_code}")
        return []
    text = BeautifulSoup(r.text, "html.parser").get_text(" | ", strip=True)
    m = re.search(r"\d{1,2}[ .](?:" + MON + r"|\d{2})", text)
    i = max(0, (m.start() if m else 0) - 100)
    DIAG.append("ХК Сибирь (страница матчей), как она устроена: " + text[i:i + 1800])
    return []


# ──────────────────────────── ДРУГИЕ ИСТОЧНИКИ ─────────────────────────────

def fetch_tg(day0):
    if not TG_CHANNELS:
        return []
    out = []
    for ch in TG_CHANNELS:
        r = requests.get(f"https://t.me/s/{ch}", headers=UA, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"t.me/s/{ch}: HTTP {r.status_code}")
        soup = BeautifulSoup(r.text, "html.parser")
        for m in soup.select("div.tgme_widget_message"):
            body = m.select_one(".tgme_widget_message_text")
            post = m.get("data-post")
            if not body or not post:
                continue
            text = body.get_text(" ", strip=True)
            low = text.lower()
            for i, word in ((0, "сегодня"), (1, "завтра")):
                day = day0 + timedelta(days=i)
                if day.strftime("%d.%m") in low or word in low:
                    tm = TIME_RE.search(text)
                    start = day.replace(hour=int(tm[1]) if tm else 12,
                                        minute=int(tm[2]) if tm else 0)
                    out.append(mk("Telegram", text[:100], "", start, None,
                                  f"https://t.me/{post}", text, time_known=bool(tm)))
                    break
    return out


def fetch_manual():
    """Ручные события из manual.json (например, домашние матчи из расписания клуба)."""
    p = Path("manual.json")
    if not p.exists():
        return []
    out = []
    for m in json.loads(p.read_text(encoding="utf-8")):
        start = datetime.strptime(f"{m['date']} {m.get('time', '19:00')}",
                                  "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        end = None
        if m.get("end"):
            end = datetime.strptime(f"{m['date']} {m['end']}",
                                    "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        out.append(mk("manual", m.get("title", ""), m.get("place", ""), start, end,
                      m.get("url", ""), "", level=m.get("level", "high")))
    return out


# ───────────────────────────────── ФИЛЬТР ──────────────────────────────────

def norm(s):
    """Строчные буквы, дефисы с пробелами вокруг схлопнуты: «Сибирь - Арена» -> «сибирь-арена»."""
    return re.sub(r"\s*[-–]\s*", "-", s.lower())


def detect_kind(ev):
    title = ev["title"].lower()
    text = ev["text"][:300].lower()
    for name, words in KINDS:
        if any(w in title or w in text for w in words):
            return name
    return ev.get("hint") or "событие"


def classify(ev):
    """Возвращает ((тип, уровень), '') или (None, причина отказа)."""
    title = ev["title"].lower()
    if ev["src"] != "Экспоцентр" and any(w in title for w in EXCLUDE):
        return None, "исключено"
    level = ev["level"]
    if not level:
        hay = norm(ev["place"]) or norm(f"{title} {ev['text'][:200]}")
        if any(v in hay for v in HIGH_VENUES):
            level = "high"
        elif any(v in hay for v in MEDIUM_VENUES):
            level = "medium"
    if not level:
        return None, "площадка не в списке"
    kind = detect_kind(ev)
    if kind == "событие" and level == "medium":
        return None, "тип не подходит"
    return (kind, level), ""


def norm_title(s):
    return re.sub(r"[^0-9a-zа-яё]+", "", s.lower())


def same_event(a, b):
    """Одно и то же событие из разных источников: то же время начала и похожее название."""
    if a["start"] != b["start"]:
        return False
    ta, tb = norm_title(a["title"]), norm_title(b["title"])
    if not ta or not tb:
        return False
    return ta == tb or ta in tb or tb in ta or difflib.SequenceMatcher(None, ta, tb).ratio() >= 0.8


def estimate_end(ev):
    if ev["end"]:
        return ev["end"], False
    return ev["start"] + timedelta(minutes=DURATION[ev["kind"]]), True


# ───────────────────────────────── ОТПРАВКА ────────────────────────────────

def fmt_event(ev):
    end, est = estimate_end(ev)
    out_to = end + timedelta(minutes=EXIT_WINDOW_MIN)
    title = html.escape(ev["title"][:100])
    place = html.escape(ev["place"]) if ev["place"] else "площадка не указана"
    t = f"{ev['start']:%H:%M}" + ("" if ev["time_known"] else " (время уточнить)")
    level = "🔥 Спрос: высокий" if ev["level"] == "high" else "🟡 Спрос: средний"
    lines = [
        f"{EMOJI[ev['kind']]} <b>{title}</b>",
        f"🕒 {t} · 📍 {place}",
        f"🚕 разъезд ≈ {end:%H:%M}–{out_to:%H:%M}" + (" (оценка)" if est else ""),
        level,
    ]
    if ev["url"]:
        lines.append(f'<a href="{html.escape(ev["url"], quote=True)}">ссылка</a>')
    return "\n".join(lines)


def split_blocks(blocks, limit=3800):
    pieces = []
    for b in blocks:  # блок длиннее лимита режем по строкам, иначе Telegram его не примет
        while len(b) > limit:
            cut = b.rfind("\n", 0, limit)
            cut = cut if cut > limit // 2 else limit
            pieces.append(b[:cut])
            b = b[cut:].lstrip("\n")
        pieces.append(b)
    chunks, cur = [], ""
    for b in pieces:
        if cur and len(cur) + len(b) + 2 > limit:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n\n{b}" if cur else b
    if cur:
        chunks.append(cur)
    return chunks


def tg_post(text, html_mode=True):
    payload = {"chat_id": TG_CHAT_ID, "text": text, "disable_web_page_preview": True}
    if html_mode:
        payload["parse_mode"] = "HTML"
    return requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                         json=payload, timeout=30)


def send(blocks):
    """Шлёт части по очереди. Если Telegram не принял разметку - повторяет простым текстом.
    Сбой одной части не мешает отправить остальные; об ошибках сообщает в конце."""
    failures = []
    for chunk in split_blocks(blocks):
        if DRY_RUN:
            print(chunk, "\n" + "-" * 40)
            continue
        try:
            r = tg_post(chunk)
            if not r.ok:
                plain = re.sub(r'<a href="([^"]*)">([^<]*)</a>', r"\2: \1", chunk)
                plain = html.unescape(re.sub(r"<[^>]+>", "", plain))[:4000]
                r = tg_post(plain, html_mode=False)
            if not r.ok:
                failures.append(f"HTTP {r.status_code} {r.text[:150]}")
        except requests.RequestException:
            failures.append("сетевая ошибка")
    if failures:
        raise RuntimeError("Telegram: " + "; ".join(failures))


# ────────────────────────────────── ГЛАВНОЕ ────────────────────────────────

def main():
    if not DRY_RUN and not (TG_TOKEN and TG_CHAT_ID):
        sys.exit("Не заданы секреты TG_TOKEN и TG_CHAT_ID")

    now = datetime.now(NSK)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    win_end = day0 + timedelta(days=2)
    today, tomorrow = day0.date(), (day0 + timedelta(days=1)).date()

    raw, errors = [], []
    sources = [("Афиша.ру", lambda: fetch_afisha(day0, win_end)),
               ("Кассы.ру", lambda: fetch_kassy(day0, win_end)),
               ("Локомотив", lambda: fetch_loko(day0, win_end)),
               ("Экспоцентр", lambda: fetch_expo(day0, win_end)),
               ("ХК Сибирь", lambda: fetch_hc_dump(day0, win_end)),
               ("Telegram", lambda: fetch_tg(day0)),
               ("manual.json", fetch_manual)]
    for name, fn in sources:
        try:
            raw += fn()
        except Exception as ex:  # один упавший источник не должен ронять остальные
            errors.append(f"{name}: {ex}")

    events, rejected, uniq = [], [], []
    for ev in raw:
        if not (day0 <= ev["start"] < win_end):
            continue
        if any(same_event(ev, u) for u in uniq):
            continue
        uniq.append(ev)
        res, why = classify(ev)
        if res is None:
            if why == "площадка не в списке" and detect_kind(ev) != "событие":
                rejected.append(f"{ev['title'][:60]} — {ev['place'] or '?'}")
            continue
        ev["kind"], ev["level"] = res
        events.append(ev)
    events.sort(key=lambda e: e["start"])

    if MODE == "evening":
        events = [e for e in events if e["start"].date() == today and
                  estimate_end(e)[0] + timedelta(minutes=EXIT_WINDOW_MIN) > now]
        if events:
            send(["🌆 <b>Сегодня вечером</b>"] + [fmt_event(e) for e in events])
    else:
        blocks = ["🚕 <b>Спрос на сегодня и завтра</b>"]
        for label, d in (("Сегодня", today), ("Завтра", tomorrow)):
            items = [e for e in events if e["start"].date() == d]
            if items:
                blocks.append(f"📅 <b>{label}, {d:%d.%m}</b>")
                blocks += [fmt_event(e) for e in items]
        if not events:
            blocks.append("Крупных событий не нашёл.")
        if errors:
            blocks.append("⚠️ Часть источников не ответила, данные неполные:\n" +
                          html.escape("\n".join(errors)))
        send(blocks)

    if MANUAL_RUN:  # диагностика только при ручном запуске
        per_src = {}
        for ev in uniq:
            per_src[ev["src"]] = per_src.get(ev["src"], 0) + 1
        per_src_txt = ", ".join(f"{k}: {v}" for k, v in per_src.items()) or "ничего"
        diag = ["ℹ️ <b>Диагностика (ручной запуск)</b>",
                f"Уникальных событий на сегодня-завтра: {len(uniq)} ({html.escape(per_src_txt)})",
                f"Прошли фильтр: {len(events)}"]
        if DIAG:
            diag.append("Страницы источников:\n" + html.escape("\n".join(DIAG)))
        sample = uniq[:8]
        if sample:
            diag.append("Как разобраны первые карточки:\n" + html.escape("\n".join(
                f"• {e['src']}: {e['title'][:34]} | {e['place'][:22]} | {e['start']:%d.%m %H:%M}"
                for e in sample)))
        if rejected:
            diag.append("Похожи на матчи/концерты, но площадки нет в списке "
                        "(добавь в HIGH_VENUES / MEDIUM_VENUES):\n" +
                        html.escape("\n".join("• " + r for r in rejected[:10])))
        if errors:
            diag.append("Ошибки:\n" + html.escape("\n".join(errors)))
        send(diag)

    if errors:
        print("\n".join(errors), file=sys.stderr)
        sys.exit(1)  # GitHub пришлёт письмо о падении


if __name__ == "__main__":
    main()#!/usr/bin/env python3
"""Агент для таксиста: матчи, концерты и массовые события в Новосибирске
на сегодня и завтра -> личное сообщение в Telegram.

Источники: Афиша.ру, Кассы.ру (nsk.kassy.ru), сайт ВК «Локомотив» (домашние
матчи), публичные Telegram-каналы (по желанию), ручной файл manual.json.
Спектакли, детские и прочая «мелочь» отбрасываются.

Режимы (переменная MODE):
  morning - дайджест на сегодня и завтра (по умолчанию)
  evening - только сегодняшний вечер, молчит, если нечего показать
"""
import difflib
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# ───────────────────────── НАСТРОЙКИ (правь здесь) ─────────────────────────

# Площадки, где событие даёт ВЫСОКИЙ спрос (подстрока, строчными буквами;
# дефисы с пробелами вокруг при сравнении схлопываются: «Сибирь - Арена» = «сибирь-арена»)
HIGH_VENUES = [
    "сибирь-арена", "сибирь арена", "ледовый дворец", "экспоцентр",
    "центральный стадион", "спартак",
]
# Площадки со СРЕДНИМ спросом
# (Мелкие залы вроде филармонии, ДК Горького, ДК Октябрьской революции убраны: их можно вернуть сюда.)
MEDIUM_VENUES = [
    "железнодорожников", "центральный парк", "площадь ленина",
    "локомотив-арена", "маяковского",
]
# Публичные Telegram-каналы с афишей города (имя без @). Пусто = не используем.
TG_CHANNELS = []

# Слова в названии, по которым событие выбрасываем
EXCLUDE = ["мастер-класс", "лекци", "экскурси", "выставк", "кинопоказ",
           "воркшоп", "квиз", "спектакл", "конкурс", "детск", "школ", "студи",
           "отчётн", "отчетн", "иммерсион"]
# Разделы Афиши (первая часть ссылки), которые не берём
SKIP_SECTIONS = {"exhibition", "excursion", "movie", "cinema", "museum",
                 "performance", "musical", "kids"}
# Подсказка типа события по разделу Афиши
SECTION_KIND = {"concert": "концерт", "standup": "шоу", "sport": "матч",
                "sports": "матч", "festival": "праздник"}
# Разделы Кассы.ру, которые берём (остальное - театр, детские, музеи... - мимо)
KASSY_CATS = {"koncerty-i-shou": "концерт", "sport": "матч", "filarmoniya": "концерт"}

# Тип события: (название, ключевые слова)
KINDS = [
    ("хоккей", ["хоккей", "кхл", "хк сибирь", "хк «сибирь»"]),
    ("футбол", ["футбол"]),
    ("баскетбол", ["баскетбол"]),
    ("матч", ["матч", "волейбол", "гандбол", "регби", "турнир", "кубок",
              "чемпионат", "бокс", "мма", "единоборств"]),
    ("концерт", ["концерт", "гастроли", "оркестр", "выступление", "тур "]),
    ("шоу", ["шоу", "представление", "цирк", "стендап", "стенд-ап"]),
    ("праздник", ["фестиваль", "ярмарка", "праздник", "масленица", "салют",
                  "день города", "ёлк", "елк", "новогодн"]),
    ("выставка", ["выставк", "форум", "конгресс"]),
]
# Примерная длительность в минутах (для оценки времени разъезда)
DURATION = {"хоккей": 150, "футбол": 120, "баскетбол": 120, "матч": 120,
            "концерт": 130, "шоу": 120, "праздник": 180, "выставка": 480, "событие": 120}
EMOJI = {"хоккей": "🏒", "футбол": "⚽", "баскетбол": "🏀", "матч": "🏆",
         "концерт": "🎤", "шоу": "🎭", "праздник": "🎉", "выставка": "🏛️", "событие": "📍"}
EXIT_WINDOW_MIN = 60  # сколько минут после конца события считаем «разъездом»

# Названия соперников волейбольного «Локомотива» по имени картинки на сайте клуба
LOKO_OPP = {
    "belogore": "Белогорье", "dinamo": "Динамо", "zenit": "Зенит (СПб)",
    "zenit-kazan": "Зенит-Казань", "kuzbass": "Кузбасс", "nova": "Нова",
    "dinamo-lo": "Динамо-ЛО", "iaroslavich": "Ярославич", "gorkii": "Горький",
    "fakel-iamal": "Факел Ямал", "gazprom-iugra": "Газпром-Югра",
    "dinamo-ural": "Динамо-Урал", "orenburzhe": "Оренбуржье", "mgtu": "МГТУ",
}

# ──────────────────────────────── ТЕХНИЧЕСКОЕ ───────────────────────────────

NSK = timezone(timedelta(hours=7))  # Новосибирск, без перехода на летнее время
TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")
MODE = os.environ.get("MODE", "morning")
DRY_RUN = os.environ.get("DRY_RUN") == "1"
MANUAL_RUN = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "ru-RU,ru;q=0.9",
}
TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
DIAG = []  # строки диагностики по страницам источников

MON = "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
MONTHS = {m: i + 1 for i, m in enumerate(MON.split("|"))}
MONTH_SLUG = ["yanvarya", "fevralya", "marta", "aprelya", "maya", "iyunya",
              "iyulya", "avgusta", "sentyabrya", "oktyabrya", "noyabrya", "dekabrya"]


def mk(src, title, place, start, end=None, url="", text="",
       time_known=True, level=None, hint=None):
    return {"src": src, "title": (title or "").strip(), "place": (place or "").strip(),
            "start": start, "end": end, "url": url or "", "text": text or "",
            "time_known": time_known, "level": level, "hint": hint}


def flatten(html_text, sep="\n", imgs=False):
    """HTML -> текст, где каждая ссылка превращена в [текст](адрес).
    imgs=True: картинки с alt превращаются в §alt§."""
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    if imgs:
        for img in list(soup.find_all("img", alt=True)):
            try:
                img.replace_with(f"§{img['alt']}§")
            except ValueError:
                continue
    for a in list(soup.find_all("a", href=True)):
        label = a.get_text(" ", strip=True).replace("\n", " ")
        try:
            a.replace_with(f"[{label}]({a['href']})")
        except ValueError:
            continue
    return soup.get_text(sep, strip=True)


def make_dt(day, mon_name, year, hh, mm, day0):
    """Дата из кусочков; без года - ближайший подходящий. None, если дата кривая."""
    try:
        y = int(year) if year else day0.year
        start = datetime(y, MONTHS[mon_name], int(day), hh, mm, tzinfo=NSK)
        if not year and start < day0 - timedelta(days=60):
            start = start.replace(year=y + 1)
        return start
    except (ValueError, KeyError):
        return None


def fetch_pages(label, urls, parse, day0, win_end, need_cards=True, hint=None):
    """Скачивает страницы, разбирает parse(html, day0) -> (события, карточек, всего)."""
    out, ok_pages, matched_total, hinted = [], 0, 0, False
    for i, url in enumerate(urls):
        if i:
            time.sleep(1)
        path = re.sub(r"^https?://[^/]+", "", url) or "/"
        try:
            r = requests.get(url, headers=UA, timeout=30)
        except requests.RequestException as ex:
            DIAG.append(f"{label} {path}: нет соединения ({type(ex).__name__})")
            continue
        if r.status_code != 200:
            DIAG.append(f"{label} {path}: HTTP {r.status_code}")
            continue
        ok_pages += 1
        evs, matched, total = parse(r.text, day0, url)
        matched_total += matched
        if matched == 0 and hint and not hinted:  # покажем, что реально лежит на странице
            idx = r.text.find(hint)
            if idx >= 0:
                hinted = True
                DIAG.append("  ↳ фрагмент страницы: " +
                            re.sub(r"\s+", " ", r.text[max(0, idx - 150):idx + 750]))
        in_win = [e for e in evs if day0 <= e["start"] < win_end]
        out += in_win
        DIAG.append(f"{label} {path}: карточек {matched}" +
                    (f" (всего на сайте {total})" if total else "") +
                    f", в окне {len(in_win)}")
    if ok_pages == 0:
        raise RuntimeError(f"{label}: ни одна страница не открылась")
    if need_cards and matched_total == 0:
        raise RuntimeError(f"{label}: страницы открылись, но карточек событий не найдено "
                           "(формат сайта мог измениться)")
    return out


# ───────────────────────────────── АФИША.РУ ────────────────────────────────

def path_of(href):
    """Адрес без домена, параметров и якоря: '/concert/x-1/'."""
    return re.sub(r"^https?://[^/]+", "", href).split("?")[0].split("#")[0]


EVENT_PATH = re.compile(r"^/(?!novosibirsk/)([a-z_\-]+)/[a-z0-9_\-]+-\d+/?$")  # /concert/nazvanie-123/
VENUE_PATH = re.compile(r"^/novosibirsk/[a-z_\-]+/[a-z0-9_\-]+-\d+/?$")       # /novosibirsk/sportbuilding/arena-55/
PRICE_RE = re.compile(r"₽|^от\s|^билет", re.I)
WHEN_RE = re.compile(
    r"(?P<days>\d{1,2}(?:\s*(?:,|и)\s*\d{1,2})*)\s+(?P<mon>" + MON + r")"
    r"(?:\s+(?P<year>\d{4}))?(?:\s+в\s+(?P<hh>\d{1,2}):(?P<mm>\d{2}))?")


def afisha_urls(day0):
    base = "https://www.afisha.ru/novosibirsk/events/"
    urls = []
    for i in (0, 1):
        d = day0 + timedelta(days=i)
        slug = f"{d.day:02d}-{MONTH_SLUG[d.month - 1]}"
        urls += [f"{base}{slug}/concerts/", f"{base}{slug}/"]
    urls.append("https://www.afisha.ru/novosibirsk/sports/")
    return urls


def page_day_of(url, day0):
    """Для адреса вида /events/28-noyabrya/ вернуть эту дату, иначе None."""
    m = re.search(r"/events/(\d{2})-([a-z]+)/", url)
    if not m or m.group(2) not in MONTH_SLUG:
        return None
    return make_dt(m.group(1), MON.split("|")[MONTH_SLUG.index(m.group(2))], None, 12, 0, day0)


def parse_when(text, day0):
    """Первая дата вида '27 ноября в 20:00' -> [(datetime, время_известно)].
    Диапазоны 'до 27 декабря' пропускаем."""
    low = text.lower()
    for m in WHEN_RE.finditer(low):
        if re.search(r"до\s*$", low[max(0, m.start() - 4):m.start()]):
            continue
        hh = int(m["hh"]) if m["hh"] else None
        res = []
        for d in re.findall(r"\d{1,2}", m["days"]):
            start = make_dt(d, m["mon"], m["year"], hh if hh is not None else 12,
                            int(m["mm"]) if m["mm"] else 0, day0)
            if start:
                res.append((start, hh is not None))
        if res:
            return res
    return []


def parse_afisha(html_text, day0, url=""):
    """Ищем ссылки на площадки; от каждой поднимаемся к карточке, где есть ссылка на событие."""
    soup = BeautifulSoup(html_text, "html.parser")
    page_day = page_day_of(url, day0)
    tm = re.search(r"Показать еще\s+\d+\s+из\s+(\d+)", soup.get_text(" ", strip=True))
    total = int(tm.group(1)) if tm else None
    events, matched, seen = [], 0, set()
    for va in soup.find_all("a", href=True):
        venue = va.get_text(" ", strip=True)
        if not venue or not VENUE_PATH.match(path_of(va["href"])):
            continue
        card, title_a = va.parent, None
        for _ in range(7):
            if card is None:
                break
            for a in card.find_all("a", href=True):
                label = a.get_text(" ", strip=True)
                if label and not PRICE_RE.search(label) and EVENT_PATH.match(path_of(a["href"])):
                    title_a = a
                    break
            if title_a:
                break
            card = card.parent
        if not title_a:
            continue
        href = title_a["href"]
        key = (path_of(href), venue, card.get_text(" ", strip=True)[:200])
        if key in seen:
            continue
        seen.add(key)
        matched += 1
        section = EVENT_PATH.match(path_of(href)).group(1)
        if section in SKIP_SECTIONS:
            continue
        url = href if href.startswith("http") else "https://www.afisha.ru" + path_of(href)
        ctext = card.get_text(" ", strip=True)
        whens = parse_when(ctext, day0)
        if not whens and page_day:  # на странице дня могут писать только «в 20:00»
            low = ctext.lower()
            tm2 = re.search(r"\bв\s+(\d{1,2}):(\d{2})\b", low)
            if tm2 and not re.search(r"до\s+\d{1,2}\s+(?:" + MON + ")", low):
                whens = [(page_day.replace(hour=int(tm2[1]), minute=int(tm2[2])), True)]
        for start, known in whens:
            events.append(mk("Афиша.ру", title_a.get_text(" ", strip=True), venue, start, None,
                             url, "", time_known=known, hint=SECTION_KIND.get(section)))
    return events, matched, total


def fetch_afisha(day0, win_end):
    return fetch_pages("Афиша", afisha_urls(day0), parse_afisha, day0, win_end,
                       hint="/concert/")


# ───────────────────────────────── КАССЫ.РУ ────────────────────────────────

KASSY_EVENT_PATH = re.compile(r"^/events/([a-z0-9\-]+)/\d+-\d+/?$")      # /events/koncerty-i-shou/3-71802409/
KASSY_VENUE_PATH = re.compile(r"^/venue/[a-z0-9\-]+-\d+/?$")             # /venue/lokomotiv-arena-205/ (без зала)
KASSY_DATE_RE = re.compile(r"(\d{1,2})\s+(" + MON + r")\s+(\d{4})\s+(\d{1,2}):(\d{2})")


def parse_kassy(html_text, day0, url=""):
    """Ищем ссылки на события; от каждой поднимаемся к карточке, где есть площадка и дата."""
    soup = BeautifulSoup(html_text, "html.parser")
    events, matched, seen = [], 0, set()
    for ta in soup.find_all("a", href=True):
        m = KASSY_EVENT_PATH.match(path_of(ta["href"]))
        title = ta.get_text(" ", strip=True)
        if not m or not title or title.lower() == "купить":
            continue
        card, va, dm = ta.parent, None, None
        for _ in range(7):
            if card is None:
                break
            va = next((a for a in card.find_all("a", href=True)
                       if a.get_text(strip=True) and KASSY_VENUE_PATH.match(path_of(a["href"]))), None)
            dm = KASSY_DATE_RE.search(card.get_text(" ", strip=True))
            if va and dm:
                break
            card = card.parent
        if not (va and dm):
            continue
        key = (path_of(ta["href"]), dm.group(0))
        if key in seen:
            continue
        seen.add(key)
        matched += 1
        hint = KASSY_CATS.get(m.group(1))
        if not hint:
            continue
        start = make_dt(dm.group(1), dm.group(2), dm.group(3), int(dm.group(4)), int(dm.group(5)), day0)
        if start:
            events.append(mk("Кассы.ру", title, va.get_text(" ", strip=True), start, None,
                             "https://nsk.kassy.ru" + path_of(ta["href"]), "", hint=hint))
    return events, matched, None


def fetch_kassy(day0, win_end):
    base = "https://nsk.kassy.ru"
    return fetch_pages("Кассы", [f"{base}/", f"{base}/events/range-today/",
                                 f"{base}/events/sport/"],
                       parse_kassy, day0, win_end, hint="/venue/")


# ────────────────────── ВОЛЕЙБОЛЬНЫЙ «ЛОКОМОТИВ» (сайт клуба) ──────────────────

# Блок «Календарь игр»: город / турнир / «29 ноября 2026» / «19:00»
LOKO_RE = re.compile(
    r"(?m)^(?P<city>[^\n§\[]+)\n(?P<tour>(?:Чемпионат|Кубок|Суперкубок|Спартакиада|Лига)[^\n]*)\n"
    r"(?P<day>\d{1,2})\s+(?P<mon>" + MON + r")\s+(?P<year>\d{4})"
    r"(?:\n(?P<hh>\d{1,2}):(?P<mm>\d{2}))?$")


def parse_loko(html_text, day0, url=""):
    text = flatten(html_text, imgs=True)
    if "Календарь игр" not in text:
        raise RuntimeError("Локомотив: на странице нет блока «Календарь игр» (формат мог измениться)")
    events, matched, prev_end = [], 0, 0
    for m in LOKO_RE.finditer(text):
        matched += 1
        segment = text[prev_end:m.start()]
        prev_end = m.end()
        if m["city"].strip() != "Новосибирск":
            continue  # выезд
        slugs = [s for s in re.findall(r"§([a-z0-9\-]+)§", segment) if s != "lokomotiv"]
        opp = LOKO_OPP.get(slugs[-1], slugs[-1]) if slugs else "соперник"
        hh = int(m["hh"]) if m["hh"] else None
        start = make_dt(m["day"], m["mon"], m["year"], hh if hh is not None else 12,
                        int(m["mm"]) if m["mm"] else 0, day0)
        if start:
            events.append(mk("Локомотив", f"Волейбол: Локомотив — {opp}", "Локомотив-Арена",
                             start, None, "https://www.lokovolley.com/", m["tour"],
                             time_known=hh is not None, hint="матч"))
    return events, matched, None


def fetch_loko(day0, win_end):
    return fetch_pages("Локомотив", ["https://www.lokovolley.com/"], parse_loko,
                       day0, win_end, need_cards=False)


# ─────────────────────────── ЭКСПОЦЕНТР (novosibexpo.ru) ──────────────────────

EXPO_BASE = "https://www.novosibexpo.ru"
EXPO_SKIP = ("/category/", "/archive", "/index", "/events.html", "/registration", "/visitors/")
EXPO_RANGE_NUM = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})\s*[-–—]\s*(\d{1,2})\.(\d{1,2})\.(\d{4})")
EXPO_NUM = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
EXPO_RU = re.compile(r"(\d{1,2})(?:\s*[-–—]\s*(\d{1,2}))?\s+(" + MON + r")(?:\s+(\d{4}))?")


def expo_range(text, day0):
    """Даты события в тексте карточки -> (первый день, последний день, найденный текст) или None."""
    try:
        m = EXPO_RANGE_NUM.search(text)
        if m:
            return (datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=NSK),
                    datetime(int(m[6]), int(m[5]), int(m[4]), tzinfo=NSK), m.group(0))
        m = EXPO_NUM.search(text)
        if m:
            a = datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=NSK)
            return a, a, m.group(0)
        m = EXPO_RU.search(text.lower())
        if m:
            a = make_dt(m[1], m[3], m[4], 10, 0, day0)
            b = make_dt(m[2] or m[1], m[3], m[4], 10, 0, day0)
            if a and b:
                return a, b, m.group(0)
    except ValueError:
        pass
    return None


def expo_event_link(a):
    """(адрес, название), если ссылка похожа на карточку события Экспоцентра, иначе None."""
    p = path_of(a["href"])
    title = a.get_text(" ", strip=True)
    if (p.startswith("/calendar/") and p.endswith(".html") and len(title) >= 8
            and not any(s in p for s in EXPO_SKIP)):
        return p, title
    return None


def parse_expo(html_text, day0, url=""):
    """Ссылки вида /calendar/....html -> события; даты ищем в тексте карточки."""
    soup = BeautifulSoup(html_text, "html.parser")
    hint = "концерт" if "koncerti" in url else "выставка"
    events, matched, seen, samples = [], 0, set(), []
    for a in soup.find_all("a", href=True):
        link = expo_event_link(a)
        if not link or link[0] in seen:
            continue
        p, title = link
        seen.add(p)
        card, rng = a.parent, None
        for _ in range(4):
            if card is None:
                break
            neighbours = {l[0] for x in card.find_all("a", href=True) if (l := expo_event_link(x))}
            if len(neighbours) > 1:  # захватили соседние карточки - чужую дату не берём
                break
            rng = expo_range(card.get_text(" ", strip=True), day0)
            if rng:
                break
            card = card.parent
        matched += 1
        if len(samples) < 6:
            samples.append(f"{title[:40]} | {rng[2] if rng else 'дата не найдена'}")
        if not rng:
            continue
        d1, d2 = rng[0].date(), rng[1].date()
        if d2 < d1 or (d2 - d1).days > 14:
            d2 = d1
        d = d1
        while d <= d2:
            start = datetime(d.year, d.month, d.day, 10, 0, tzinfo=NSK)
            if day0 <= start < day0 + timedelta(days=2):
                events.append(mk("Экспоцентр", title, "Новосибирск Экспоцентр", start, None,
                                 EXPO_BASE + p, "", time_known=False, level="medium", hint=hint))
            d += timedelta(days=1)
    if MANUAL_RUN:
        DIAG.append(f"Экспоцентр {path_of(url)} - примеры: " + ("; ".join(samples) or "ссылок на события не нашёл"))
        if matched == 0:
            DIAG.append("  ↳ текст страницы: " + soup.get_text(" | ", strip=True)[:700])
    return events, matched, None


def fetch_expo(day0, win_end):
    return fetch_pages("Экспоцентр", [f"{EXPO_BASE}/calendar/events.html",
                                      f"{EXPO_BASE}/calendar/category/koncerti_i_show.html"],
                       parse_expo, day0, win_end, need_cards=False)


def fetch_hc_dump(day0, win_end):
    """Только ручной запуск: показывает, как устроена страница матчей ХК «Сибирь» (разбора пока нет)."""
    if not MANUAL_RUN:
        return []
    try:
        r = requests.get("https://hcsibir.ru/championship/?view=matches&self=Y", headers=UA, timeout=30)
    except requests.RequestException as ex:
        DIAG.append(f"ХК Сибирь: нет соединения ({type(ex).__name__})")
        return []
    if r.status_code != 200:
        DIAG.append(f"ХК Сибирь: HTTP {r.status_code}")
        return []
    text = BeautifulSoup(r.text, "html.parser").get_text(" | ", strip=True)
    m = re.search(r"\d{1,2}[ .](?:" + MON + r"|\d{2})", text)
    i = max(0, (m.start() if m else 0) - 100)
    DIAG.append("ХК Сибирь (страница матчей), как она устроена: " + text[i:i + 1500])
    return []


# ──────────────────────────── ДРУГИЕ ИСТОЧНИКИ ─────────────────────────────

def fetch_tg(day0):
    if not TG_CHANNELS:
        return []
    out = []
    for ch in TG_CHANNELS:
        r = requests.get(f"https://t.me/s/{ch}", headers=UA, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"t.me/s/{ch}: HTTP {r.status_code}")
        soup = BeautifulSoup(r.text, "html.parser")
        for m in soup.select("div.tgme_widget_message"):
            body = m.select_one(".tgme_widget_message_text")
            post = m.get("data-post")
            if not body or not post:
                continue
            text = body.get_text(" ", strip=True)
            low = text.lower()
            for i, word in ((0, "сегодня"), (1, "завтра")):
                day = day0 + timedelta(days=i)
                if day.strftime("%d.%m") in low or word in low:
                    tm = TIME_RE.search(text)
                    start = day.replace(hour=int(tm[1]) if tm else 12,
                                        minute=int(tm[2]) if tm else 0)
                    out.append(mk("Telegram", text[:100], "", start, None,
                                  f"https://t.me/{post}", text, time_known=bool(tm)))
                    break
    return out


def fetch_manual():
    """Ручные события из manual.json (например, домашние матчи из расписания клуба)."""
    p = Path("manual.json")
    if not p.exists():
        return []
    out = []
    for m in json.loads(p.read_text(encoding="utf-8")):
        start = datetime.strptime(f"{m['date']} {m.get('time', '19:00')}",
                                  "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        end = None
        if m.get("end"):
            end = datetime.strptime(f"{m['date']} {m['end']}",
                                    "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        out.append(mk("manual", m.get("title", ""), m.get("place", ""), start, end,
                      m.get("url", ""), "", level=m.get("level", "high")))
    return out


# ───────────────────────────────── ФИЛЬТР ──────────────────────────────────

def norm(s):
    """Строчные буквы, дефисы с пробелами вокруг схлопнуты: «Сибирь - Арена» -> «сибирь-арена»."""
    return re.sub(r"\s*[-–]\s*", "-", s.lower())


def detect_kind(ev):
    title = ev["title"].lower()
    text = ev["text"][:300].lower()
    for name, words in KINDS:
        if any(w in title or w in text for w in words):
            return name
    return ev.get("hint") or "событие"


def classify(ev):
    """Возвращает ((тип, уровень), '') или (None, причина отказа)."""
    title = ev["title"].lower()
    if ev["src"] != "Экспоцентр" and any(w in title for w in EXCLUDE):
        return None, "исключено"
    level = ev["level"]
    if not level:
        hay = norm(ev["place"]) or norm(f"{title} {ev['text'][:200]}")
        if any(v in hay for v in HIGH_VENUES):
            level = "high"
        elif any(v in hay for v in MEDIUM_VENUES):
            level = "medium"
    if not level:
        return None, "площадка не в списке"
    kind = detect_kind(ev)
    if kind == "событие" and level == "medium":
        return None, "тип не подходит"
    return (kind, level), ""


def norm_title(s):
    return re.sub(r"[^0-9a-zа-яё]+", "", s.lower())


def same_event(a, b):
    """Одно и то же событие из разных источников: то же время начала и похожее название."""
    if a["start"] != b["start"]:
        return False
    ta, tb = norm_title(a["title"]), norm_title(b["title"])
    if not ta or not tb:
        return False
    return ta == tb or ta in tb or tb in ta or difflib.SequenceMatcher(None, ta, tb).ratio() >= 0.8


def estimate_end(ev):
    if ev["end"]:
        return ev["end"], False
    return ev["start"] + timedelta(minutes=DURATION[ev["kind"]]), True


# ───────────────────────────────── ОТПРАВКА ────────────────────────────────

def fmt_event(ev):
    end, est = estimate_end(ev)
    out_to = end + timedelta(minutes=EXIT_WINDOW_MIN)
    title = html.escape(ev["title"][:100])
    place = html.escape(ev["place"]) if ev["place"] else "площадка не указана"
    t = f"{ev['start']:%H:%M}" + ("" if ev["time_known"] else " (время уточнить)")
    level = "🔥 Спрос: высокий" if ev["level"] == "high" else "🟡 Спрос: средний"
    lines = [
        f"{EMOJI[ev['kind']]} <b>{title}</b>",
        f"🕒 {t} · 📍 {place}",
        f"🚕 разъезд ≈ {end:%H:%M}–{out_to:%H:%M}" + (" (оценка)" if est else ""),
        level,
    ]
    if ev["url"]:
        lines.append(f'<a href="{html.escape(ev["url"], quote=True)}">ссылка</a>')
    return "\n".join(lines)


def split_blocks(blocks, limit=3800):
    chunks, cur = [], ""
    for b in blocks:
        if cur and len(cur) + len(b) + 2 > limit:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n\n{b}" if cur else b
    if cur:
        chunks.append(cur)
    return chunks


def send(blocks):
    for chunk in split_blocks(blocks):
        if DRY_RUN:
            print(chunk, "\n" + "-" * 40)
            continue
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                json={"chat_id": TG_CHAT_ID, "text": chunk, "parse_mode": "HTML",
                      "disable_web_page_preview": True},
                timeout=30)
        except requests.RequestException:
            raise RuntimeError("Telegram: сетевая ошибка") from None
        if not r.ok:
            raise RuntimeError(f"Telegram: HTTP {r.status_code} {r.text[:200]}")


# ────────────────────────────────── ГЛАВНОЕ ────────────────────────────────

def main():
    if not DRY_RUN and not (TG_TOKEN and TG_CHAT_ID):
        sys.exit("Не заданы секреты TG_TOKEN и TG_CHAT_ID")

    now = datetime.now(NSK)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    win_end = day0 + timedelta(days=2)
    today, tomorrow = day0.date(), (day0 + timedelta(days=1)).date()

    raw, errors = [], []
    sources = [("Афиша.ру", lambda: fetch_afisha(day0, win_end)),
               ("Кассы.ру", lambda: fetch_kassy(day0, win_end)),
               ("Локомотив", lambda: fetch_loko(day0, win_end)),
               ("Экспоцентр", lambda: fetch_expo(day0, win_end)),
               ("ХК Сибирь", lambda: fetch_hc_dump(day0, win_end)),
               ("Telegram", lambda: fetch_tg(day0)),
               ("manual.json", fetch_manual)]
    for name, fn in sources:
        try:
            raw += fn()
        except Exception as ex:  # один упавший источник не должен ронять остальные
            errors.append(f"{name}: {ex}")

    events, rejected, uniq = [], [], []
    for ev in raw:
        if not (day0 <= ev["start"] < win_end):
            continue
        if any(same_event(ev, u) for u in uniq):
            continue
        uniq.append(ev)
        res, why = classify(ev)
        if res is None:
            if why == "площадка не в списке" and detect_kind(ev) != "событие":
                rejected.append(f"{ev['title'][:60]} — {ev['place'] or '?'}")
            continue
        ev["kind"], ev["level"] = res
        events.append(ev)
    events.sort(key=lambda e: e["start"])

    if MODE == "evening":
        events = [e for e in events if e["start"].date() == today and
                  estimate_end(e)[0] + timedelta(minutes=EXIT_WINDOW_MIN) > now]
        if events:
            send(["🌆 <b>Сегодня вечером</b>"] + [fmt_event(e) for e in events])
    else:
        blocks = ["🚕 <b>Спрос на сегодня и завтра</b>"]
        for label, d in (("Сегодня", today), ("Завтра", tomorrow)):
            items = [e for e in events if e["start"].date() == d]
            if items:
                blocks.append(f"📅 <b>{label}, {d:%d.%m}</b>")
                blocks += [fmt_event(e) for e in items]
        if not events:
            blocks.append("Крупных событий не нашёл.")
        if errors:
            blocks.append("⚠️ Часть источников не ответила, данные неполные:\n" +
                          html.escape("\n".join(errors)))
        send(blocks)

    if MANUAL_RUN:  # диагностика только при ручном запуске
        per_src = {}
        for ev in uniq:
            per_src[ev["src"]] = per_src.get(ev["src"], 0) + 1
        per_src_txt = ", ".join(f"{k}: {v}" for k, v in per_src.items()) or "ничего"
        diag = ["ℹ️ <b>Диагностика (ручной запуск)</b>",
                f"Уникальных событий на сегодня-завтра: {len(uniq)} ({html.escape(per_src_txt)})",
                f"Прошли фильтр: {len(events)}"]
        if DIAG:
            diag.append("Страницы источников:\n" + html.escape("\n".join(DIAG)))
        sample = uniq[:8]
        if sample:
            diag.append("Как разобраны первые карточки:\n" + html.escape("\n".join(
                f"• {e['src']}: {e['title'][:34]} | {e['place'][:22]} | {e['start']:%d.%m %H:%M}"
                for e in sample)))
        if rejected:
            diag.append("Похожи на матчи/концерты, но площадки нет в списке "
                        "(добавь в HIGH_VENUES / MEDIUM_VENUES):\n" +
                        html.escape("\n".join("• " + r for r in rejected[:10])))
        if errors:
            diag.append("Ошибки:\n" + html.escape("\n".join(errors)))
        send(diag)

    if errors:
        print("\n".join(errors), file=sys.stderr)
        sys.exit(1)  # GitHub пришлёт письмо о падении


if __name__ == "__main__":
    main()#!/usr/bin/env python3
"""Агент для таксиста: матчи, концерты и массовые события в Новосибирске
на сегодня и завтра -> личное сообщение в Telegram.

Источники: Афиша.ру, Кассы.ру (nsk.kassy.ru), сайт ВК «Локомотив» (домашние
матчи), публичные Telegram-каналы (по желанию), ручной файл manual.json.
Спектакли, детские и прочая «мелочь» отбрасываются.

Режимы (переменная MODE):
  morning - дайджест на сегодня и завтра (по умолчанию)
  evening - только сегодняшний вечер, молчит, если нечего показать
"""
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# ───────────────────────── НАСТРОЙКИ (правь здесь) ─────────────────────────

# Площадки, где событие даёт ВЫСОКИЙ спрос (подстрока, строчными буквами;
# дефисы с пробелами вокруг при сравнении схлопываются: «Сибирь - Арена» = «сибирь-арена»)
HIGH_VENUES = [
    "сибирь-арена", "сибирь арена", "ледовый дворец", "экспоцентр",
    "центральный стадион", "спартак",
]
# Площадки со СРЕДНИМ спросом
MEDIUM_VENUES = [
    "горького", "филармони", "железнодорожников", "октябрьской революции",
    "центральный парк", "площадь ленина", "локомотив-арена", "маяковского",
]
# Публичные Telegram-каналы с афишей города (имя без @). Пусто = не используем.
TG_CHANNELS = []

# Слова в названии, по которым событие выбрасываем
EXCLUDE = ["мастер-класс", "лекци", "экскурси", "выставк", "кинопоказ",
           "воркшоп", "квиз", "спектакл"]
# Разделы Афиши (первая часть ссылки), которые не берём
SKIP_SECTIONS = {"exhibition", "excursion", "movie", "cinema", "museum",
                 "performance", "musical", "kids"}
# Подсказка типа события по разделу Афиши
SECTION_KIND = {"concert": "концерт", "standup": "шоу", "sport": "матч",
                "sports": "матч", "festival": "праздник"}
# Разделы Кассы.ру, которые берём (остальное - театр, детские, музеи... - мимо)
KASSY_CATS = {"koncerty-i-shou": "концерт", "sport": "матч", "filarmoniya": "концерт"}

# Тип события: (название, ключевые слова)
KINDS = [
    ("хоккей", ["хоккей", "кхл", "хк сибирь", "хк «сибирь»"]),
    ("футбол", ["футбол"]),
    ("баскетбол", ["баскетбол"]),
    ("матч", ["матч", "волейбол", "гандбол", "регби", "турнир", "кубок",
              "чемпионат", "бокс", "мма", "единоборств"]),
    ("концерт", ["концерт", "гастроли", "оркестр", "выступление", "тур "]),
    ("шоу", ["шоу", "представление", "цирк", "стендап", "стенд-ап"]),
    ("праздник", ["фестиваль", "ярмарка", "праздник", "масленица", "салют",
                  "день города", "ёлк", "елк", "новогодн"]),
]
# Примерная длительность в минутах (для оценки времени разъезда)
DURATION = {"хоккей": 150, "футбол": 120, "баскетбол": 120, "матч": 120,
            "концерт": 130, "шоу": 120, "праздник": 180, "событие": 120}
EMOJI = {"хоккей": "🏒", "футбол": "⚽", "баскетбол": "🏀", "матч": "🏆",
         "концерт": "🎤", "шоу": "🎭", "праздник": "🎉", "событие": "📍"}
EXIT_WINDOW_MIN = 60  # сколько минут после конца события считаем «разъездом»

# Названия соперников волейбольного «Локомотива» по имени картинки на сайте клуба
LOKO_OPP = {
    "belogore": "Белогорье", "dinamo": "Динамо", "zenit": "Зенит (СПб)",
    "zenit-kazan": "Зенит-Казань", "kuzbass": "Кузбасс", "nova": "Нова",
    "dinamo-lo": "Динамо-ЛО", "iaroslavich": "Ярославич", "gorkii": "Горький",
    "fakel-iamal": "Факел Ямал", "gazprom-iugra": "Газпром-Югра",
    "dinamo-ural": "Динамо-Урал", "orenburzhe": "Оренбуржье", "mgtu": "МГТУ",
}

# ──────────────────────────────── ТЕХНИЧЕСКОЕ ───────────────────────────────

NSK = timezone(timedelta(hours=7))  # Новосибирск, без перехода на летнее время
TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")
MODE = os.environ.get("MODE", "morning")
DRY_RUN = os.environ.get("DRY_RUN") == "1"
MANUAL_RUN = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "ru-RU,ru;q=0.9",
}
TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
DIAG = []  # строки диагностики по страницам источников

MON = "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
MONTHS = {m: i + 1 for i, m in enumerate(MON.split("|"))}
MONTH_SLUG = ["yanvarya", "fevralya", "marta", "aprelya", "maya", "iyunya",
              "iyulya", "avgusta", "sentyabrya", "oktyabrya", "noyabrya", "dekabrya"]


def mk(src, title, place, start, end=None, url="", text="",
       time_known=True, level=None, hint=None):
    return {"src": src, "title": (title or "").strip(), "place": (place or "").strip(),
            "start": start, "end": end, "url": url or "", "text": text or "",
            "time_known": time_known, "level": level, "hint": hint}


def flatten(html_text, sep="\n", imgs=False):
    """HTML -> текст, где каждая ссылка превращена в [текст](адрес).
    imgs=True: картинки с alt превращаются в §alt§."""
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    if imgs:
        for img in list(soup.find_all("img", alt=True)):
            try:
                img.replace_with(f"§{img['alt']}§")
            except ValueError:
                continue
    for a in list(soup.find_all("a", href=True)):
        label = a.get_text(" ", strip=True).replace("\n", " ")
        try:
            a.replace_with(f"[{label}]({a['href']})")
        except ValueError:
            continue
    return soup.get_text(sep, strip=True)


def make_dt(day, mon_name, year, hh, mm, day0):
    """Дата из кусочков; без года - ближайший подходящий. None, если дата кривая."""
    try:
        y = int(year) if year else day0.year
        start = datetime(y, MONTHS[mon_name], int(day), hh, mm, tzinfo=NSK)
        if not year and start < day0 - timedelta(days=60):
            start = start.replace(year=y + 1)
        return start
    except (ValueError, KeyError):
        return None


def fetch_pages(label, urls, parse, day0, win_end, need_cards=True, hint=None):
    """Скачивает страницы, разбирает parse(html, day0) -> (события, карточек, всего)."""
    out, ok_pages, matched_total, hinted = [], 0, 0, False
    for i, url in enumerate(urls):
        if i:
            time.sleep(1)
        path = re.sub(r"^https?://[^/]+", "", url) or "/"
        try:
            r = requests.get(url, headers=UA, timeout=30)
        except requests.RequestException as ex:
            DIAG.append(f"{label} {path}: нет соединения ({type(ex).__name__})")
            continue
        if r.status_code != 200:
            DIAG.append(f"{label} {path}: HTTP {r.status_code}")
            continue
        ok_pages += 1
        evs, matched, total = parse(r.text, day0, url)
        matched_total += matched
        if matched == 0 and hint and not hinted:  # покажем, что реально лежит на странице
            idx = r.text.find(hint)
            if idx >= 0:
                hinted = True
                DIAG.append("  ↳ фрагмент страницы: " +
                            re.sub(r"\s+", " ", r.text[max(0, idx - 150):idx + 750]))
        in_win = [e for e in evs if day0 <= e["start"] < win_end]
        out += in_win
        DIAG.append(f"{label} {path}: карточек {matched}" +
                    (f" (всего на сайте {total})" if total else "") +
                    f", в окне {len(in_win)}")
    if ok_pages == 0:
        raise RuntimeError(f"{label}: ни одна страница не открылась")
    if need_cards and matched_total == 0:
        raise RuntimeError(f"{label}: страницы открылись, но карточек событий не найдено "
                           "(формат сайта мог измениться)")
    return out


# ───────────────────────────────── АФИША.РУ ────────────────────────────────

def path_of(href):
    """Адрес без домена, параметров и якоря: '/concert/x-1/'."""
    return re.sub(r"^https?://[^/]+", "", href).split("?")[0].split("#")[0]


EVENT_PATH = re.compile(r"^/(?!novosibirsk/)([a-z_\-]+)/[a-z0-9_\-]+-\d+/?$")  # /concert/nazvanie-123/
VENUE_PATH = re.compile(r"^/novosibirsk/[a-z_\-]+/[a-z0-9_\-]+-\d+/?$")       # /novosibirsk/sportbuilding/arena-55/
PRICE_RE = re.compile(r"₽|^от\s|^билет", re.I)
WHEN_RE = re.compile(
    r"(?P<days>\d{1,2}(?:\s*(?:,|и)\s*\d{1,2})*)\s+(?P<mon>" + MON + r")"
    r"(?:\s+(?P<year>\d{4}))?(?:\s+в\s+(?P<hh>\d{1,2}):(?P<mm>\d{2}))?")


def afisha_urls(day0):
    base = "https://www.afisha.ru/novosibirsk/events/"
    urls = []
    for i in (0, 1):
        d = day0 + timedelta(days=i)
        slug = f"{d.day:02d}-{MONTH_SLUG[d.month - 1]}"
        urls += [f"{base}{slug}/concerts/", f"{base}{slug}/"]
    urls.append("https://www.afisha.ru/novosibirsk/sports/")
    return urls


def page_day_of(url, day0):
    """Для адреса вида /events/28-noyabrya/ вернуть эту дату, иначе None."""
    m = re.search(r"/events/(\d{2})-([a-z]+)/", url)
    if not m or m.group(2) not in MONTH_SLUG:
        return None
    return make_dt(m.group(1), MON.split("|")[MONTH_SLUG.index(m.group(2))], None, 12, 0, day0)


def parse_when(text, day0):
    """Первая дата вида '27 ноября в 20:00' -> [(datetime, время_известно)].
    Диапазоны 'до 27 декабря' пропускаем."""
    low = text.lower()
    for m in WHEN_RE.finditer(low):
        if re.search(r"до\s*$", low[max(0, m.start() - 4):m.start()]):
            continue
        hh = int(m["hh"]) if m["hh"] else None
        res = []
        for d in re.findall(r"\d{1,2}", m["days"]):
            start = make_dt(d, m["mon"], m["year"], hh if hh is not None else 12,
                            int(m["mm"]) if m["mm"] else 0, day0)
            if start:
                res.append((start, hh is not None))
        if res:
            return res
    return []


def parse_afisha(html_text, day0, url=""):
    """Ищем ссылки на площадки; от каждой поднимаемся к карточке, где есть ссылка на событие."""
    soup = BeautifulSoup(html_text, "html.parser")
    page_day = page_day_of(url, day0)
    tm = re.search(r"Показать еще\s+\d+\s+из\s+(\d+)", soup.get_text(" ", strip=True))
    total = int(tm.group(1)) if tm else None
    events, matched, seen = [], 0, set()
    for va in soup.find_all("a", href=True):
        venue = va.get_text(" ", strip=True)
        if not venue or not VENUE_PATH.match(path_of(va["href"])):
            continue
        card, title_a = va.parent, None
        for _ in range(7):
            if card is None:
                break
            for a in card.find_all("a", href=True):
                label = a.get_text(" ", strip=True)
                if label and not PRICE_RE.search(label) and EVENT_PATH.match(path_of(a["href"])):
                    title_a = a
                    break
            if title_a:
                break
            card = card.parent
        if not title_a:
            continue
        href = title_a["href"]
        key = (path_of(href), venue, card.get_text(" ", strip=True)[:200])
        if key in seen:
            continue
        seen.add(key)
        matched += 1
        section = EVENT_PATH.match(path_of(href)).group(1)
        if section in SKIP_SECTIONS:
            continue
        url = href if href.startswith("http") else "https://www.afisha.ru" + path_of(href)
        ctext = card.get_text(" ", strip=True)
        whens = parse_when(ctext, day0)
        if not whens and page_day:  # на странице дня могут писать только «в 20:00»
            low = ctext.lower()
            tm2 = re.search(r"\bв\s+(\d{1,2}):(\d{2})\b", low)
            if tm2 and not re.search(r"до\s+\d{1,2}\s+(?:" + MON + ")", low):
                whens = [(page_day.replace(hour=int(tm2[1]), minute=int(tm2[2])), True)]
        for start, known in whens:
            events.append(mk("Афиша.ру", title_a.get_text(" ", strip=True), venue, start, None,
                             url, "", time_known=known, hint=SECTION_KIND.get(section)))
    return events, matched, total


def fetch_afisha(day0, win_end):
    return fetch_pages("Афиша", afisha_urls(day0), parse_afisha, day0, win_end,
                       hint="/concert/")


# ───────────────────────────────── КАССЫ.РУ ────────────────────────────────

KASSY_EVENT_PATH = re.compile(r"^/events/([a-z0-9\-]+)/\d+-\d+/?$")      # /events/koncerty-i-shou/3-71802409/
KASSY_VENUE_PATH = re.compile(r"^/venue/[a-z0-9\-]+-\d+/?$")             # /venue/lokomotiv-arena-205/ (без зала)
KASSY_DATE_RE = re.compile(r"(\d{1,2})\s+(" + MON + r")\s+(\d{4})\s+(\d{1,2}):(\d{2})")


def parse_kassy(html_text, day0, url=""):
    """Ищем ссылки на события; от каждой поднимаемся к карточке, где есть площадка и дата."""
    soup = BeautifulSoup(html_text, "html.parser")
    events, matched, seen = [], 0, set()
    for ta in soup.find_all("a", href=True):
        m = KASSY_EVENT_PATH.match(path_of(ta["href"]))
        title = ta.get_text(" ", strip=True)
        if not m or not title or title.lower() == "купить":
            continue
        card, va, dm = ta.parent, None, None
        for _ in range(7):
            if card is None:
                break
            va = next((a for a in card.find_all("a", href=True)
                       if a.get_text(strip=True) and KASSY_VENUE_PATH.match(path_of(a["href"]))), None)
            dm = KASSY_DATE_RE.search(card.get_text(" ", strip=True))
            if va and dm:
                break
            card = card.parent
        if not (va and dm):
            continue
        key = (path_of(ta["href"]), dm.group(0))
        if key in seen:
            continue
        seen.add(key)
        matched += 1
        hint = KASSY_CATS.get(m.group(1))
        if not hint:
            continue
        start = make_dt(dm.group(1), dm.group(2), dm.group(3), int(dm.group(4)), int(dm.group(5)), day0)
        if start:
            events.append(mk("Кассы.ру", title, va.get_text(" ", strip=True), start, None,
                             "https://nsk.kassy.ru" + path_of(ta["href"]), "", hint=hint))
    return events, matched, None


def fetch_kassy(day0, win_end):
    base = "https://nsk.kassy.ru"
    return fetch_pages("Кассы", [f"{base}/", f"{base}/events/range-today/",
                                 f"{base}/events/sport/"],
                       parse_kassy, day0, win_end, hint="/venue/")


# ────────────────────── ВОЛЕЙБОЛЬНЫЙ «ЛОКОМОТИВ» (сайт клуба) ──────────────────

# Блок «Календарь игр»: город / турнир / «29 ноября 2026» / «19:00»
LOKO_RE = re.compile(
    r"(?m)^(?P<city>[^\n§\[]+)\n(?P<tour>(?:Чемпионат|Кубок|Суперкубок|Спартакиада|Лига)[^\n]*)\n"
    r"(?P<day>\d{1,2})\s+(?P<mon>" + MON + r")\s+(?P<year>\d{4})"
    r"(?:\n(?P<hh>\d{1,2}):(?P<mm>\d{2}))?$")


def parse_loko(html_text, day0, url=""):
    text = flatten(html_text, imgs=True)
    if "Календарь игр" not in text:
        raise RuntimeError("Локомотив: на странице нет блока «Календарь игр» (формат мог измениться)")
    events, matched, prev_end = [], 0, 0
    for m in LOKO_RE.finditer(text):
        matched += 1
        segment = text[prev_end:m.start()]
        prev_end = m.end()
        if m["city"].strip() != "Новосибирск":
            continue  # выезд
        slugs = [s for s in re.findall(r"§([a-z0-9\-]+)§", segment) if s != "lokomotiv"]
        opp = LOKO_OPP.get(slugs[-1], slugs[-1]) if slugs else "соперник"
        hh = int(m["hh"]) if m["hh"] else None
        start = make_dt(m["day"], m["mon"], m["year"], hh if hh is not None else 12,
                        int(m["mm"]) if m["mm"] else 0, day0)
        if start:
            events.append(mk("Локомотив", f"Волейбол: Локомотив — {opp}", "Локомотив-Арена",
                             start, None, "https://www.lokovolley.com/", m["tour"],
                             time_known=hh is not None, hint="матч"))
    return events, matched, None


def fetch_loko(day0, win_end):
    return fetch_pages("Локомотив", ["https://www.lokovolley.com/"], parse_loko,
                       day0, win_end, need_cards=False)


# ──────────────────────────── ДРУГИЕ ИСТОЧНИКИ ─────────────────────────────

def fetch_tg(day0):
    if not TG_CHANNELS:
        return []
    out = []
    for ch in TG_CHANNELS:
        r = requests.get(f"https://t.me/s/{ch}", headers=UA, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"t.me/s/{ch}: HTTP {r.status_code}")
        soup = BeautifulSoup(r.text, "html.parser")
        for m in soup.select("div.tgme_widget_message"):
            body = m.select_one(".tgme_widget_message_text")
            post = m.get("data-post")
            if not body or not post:
                continue
            text = body.get_text(" ", strip=True)
            low = text.lower()
            for i, word in ((0, "сегодня"), (1, "завтра")):
                day = day0 + timedelta(days=i)
                if day.strftime("%d.%m") in low or word in low:
                    tm = TIME_RE.search(text)
                    start = day.replace(hour=int(tm[1]) if tm else 12,
                                        minute=int(tm[2]) if tm else 0)
                    out.append(mk("Telegram", text[:100], "", start, None,
                                  f"https://t.me/{post}", text, time_known=bool(tm)))
                    break
    return out


def fetch_manual():
    """Ручные события из manual.json (например, домашние матчи из расписания клуба)."""
    p = Path("manual.json")
    if not p.exists():
        return []
    out = []
    for m in json.loads(p.read_text(encoding="utf-8")):
        start = datetime.strptime(f"{m['date']} {m.get('time', '19:00')}",
                                  "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        end = None
        if m.get("end"):
            end = datetime.strptime(f"{m['date']} {m['end']}",
                                    "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        out.append(mk("manual", m.get("title", ""), m.get("place", ""), start, end,
                      m.get("url", ""), "", level=m.get("level", "high")))
    return out


# ───────────────────────────────── ФИЛЬТР ──────────────────────────────────

def norm(s):
    """Строчные буквы, дефисы с пробелами вокруг схлопнуты: «Сибирь - Арена» -> «сибирь-арена»."""
    return re.sub(r"\s*[-–]\s*", "-", s.lower())


def detect_kind(ev):
    title = ev["title"].lower()
    text = ev["text"][:300].lower()
    for name, words in KINDS:
        if any(w in title or w in text for w in words):
            return name
    return ev.get("hint") or "событие"


def classify(ev):
    """Возвращает ((тип, уровень), '') или (None, причина отказа)."""
    title = ev["title"].lower()
    if any(w in title for w in EXCLUDE):
        return None, "исключено"
    level = ev["level"]
    if not level:
        hay = norm(ev["place"]) or norm(f"{title} {ev['text'][:200]}")
        if any(v in hay for v in HIGH_VENUES):
            level = "high"
        elif any(v in hay for v in MEDIUM_VENUES):
            level = "medium"
    if not level:
        return None, "площадка не в списке"
    kind = detect_kind(ev)
    if kind == "событие" and level == "medium":
        return None, "тип не подходит"
    return (kind, level), ""


def estimate_end(ev):
    if ev["end"]:
        return ev["end"], False
    return ev["start"] + timedelta(minutes=DURATION[ev["kind"]]), True


# ───────────────────────────────── ОТПРАВКА ────────────────────────────────

def fmt_event(ev):
    end, est = estimate_end(ev)
    out_to = end + timedelta(minutes=EXIT_WINDOW_MIN)
    title = html.escape(ev["title"][:100])
    place = html.escape(ev["place"]) if ev["place"] else "площадка не указана"
    t = f"{ev['start']:%H:%M}" + ("" if ev["time_known"] else " (время уточнить)")
    level = "🔥 Спрос: высокий" if ev["level"] == "high" else "🟡 Спрос: средний"
    lines = [
        f"{EMOJI[ev['kind']]} <b>{title}</b>",
        f"🕒 {t} · 📍 {place}",
        f"🚕 разъезд ≈ {end:%H:%M}–{out_to:%H:%M}" + (" (оценка)" if est else ""),
        level,
    ]
    if ev["url"]:
        lines.append(f'<a href="{html.escape(ev["url"], quote=True)}">ссылка</a>')
    return "\n".join(lines)


def split_blocks(blocks, limit=3800):
    chunks, cur = [], ""
    for b in blocks:
        if cur and len(cur) + len(b) + 2 > limit:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n\n{b}" if cur else b
    if cur:
        chunks.append(cur)
    return chunks


def send(blocks):
    for chunk in split_blocks(blocks):
        if DRY_RUN:
            print(chunk, "\n" + "-" * 40)
            continue
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                json={"chat_id": TG_CHAT_ID, "text": chunk, "parse_mode": "HTML",
                      "disable_web_page_preview": True},
                timeout=30)
        except requests.RequestException:
            raise RuntimeError("Telegram: сетевая ошибка") from None
        if not r.ok:
            raise RuntimeError(f"Telegram: HTTP {r.status_code} {r.text[:200]}")


# ────────────────────────────────── ГЛАВНОЕ ────────────────────────────────

def main():
    if not DRY_RUN and not (TG_TOKEN and TG_CHAT_ID):
        sys.exit("Не заданы секреты TG_TOKEN и TG_CHAT_ID")

    now = datetime.now(NSK)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    win_end = day0 + timedelta(days=2)
    today, tomorrow = day0.date(), (day0 + timedelta(days=1)).date()

    raw, errors = [], []
    sources = [("Афиша.ру", lambda: fetch_afisha(day0, win_end)),
               ("Кассы.ру", lambda: fetch_kassy(day0, win_end)),
               ("Локомотив", lambda: fetch_loko(day0, win_end)),
               ("Telegram", lambda: fetch_tg(day0)),
               ("manual.json", fetch_manual)]
    for name, fn in sources:
        try:
            raw += fn()
        except Exception as ex:  # один упавший источник не должен ронять остальные
            errors.append(f"{name}: {ex}")

    events, rejected, seen, uniq = [], [], set(), []
    for ev in raw:
        if not (day0 <= ev["start"] < win_end):
            continue
        key = (ev["title"].lower(), ev["start"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(ev)
        res, why = classify(ev)
        if res is None:
            if why == "площадка не в списке" and detect_kind(ev) != "событие":
                rejected.append(f"{ev['title'][:60]} — {ev['place'] or '?'}")
            continue
        ev["kind"], ev["level"] = res
        events.append(ev)
    events.sort(key=lambda e: e["start"])

    if MODE == "evening":
        events = [e for e in events if e["start"].date() == today and
                  estimate_end(e)[0] + timedelta(minutes=EXIT_WINDOW_MIN) > now]
        if events:
            send(["🌆 <b>Сегодня вечером</b>"] + [fmt_event(e) for e in events])
    else:
        blocks = ["🚕 <b>Спрос на сегодня и завтра</b>"]
        for label, d in (("Сегодня", today), ("Завтра", tomorrow)):
            items = [e for e in events if e["start"].date() == d]
            if items:
                blocks.append(f"📅 <b>{label}, {d:%d.%m}</b>")
                blocks += [fmt_event(e) for e in items]
        if not events:
            blocks.append("Крупных событий не нашёл.")
        if errors:
            blocks.append("⚠️ Часть источников не ответила, данные неполные:\n" +
                          html.escape("\n".join(errors)))
        send(blocks)

    if MANUAL_RUN:  # диагностика только при ручном запуске
        per_src = {}
        for ev in uniq:
            per_src[ev["src"]] = per_src.get(ev["src"], 0) + 1
        per_src_txt = ", ".join(f"{k}: {v}" for k, v in per_src.items()) or "ничего"
        diag = ["ℹ️ <b>Диагностика (ручной запуск)</b>",
                f"Уникальных событий на сегодня-завтра: {len(uniq)} ({html.escape(per_src_txt)})",
                f"Прошли фильтр: {len(events)}"]
        if DIAG:
            diag.append("Страницы источников:\n" + html.escape("\n".join(DIAG)))
        sample = uniq[:8]
        if sample:
            diag.append("Как разобраны первые карточки:\n" + html.escape("\n".join(
                f"• {e['src']}: {e['title'][:34]} | {e['place'][:22]} | {e['start']:%d.%m %H:%M}"
                for e in sample)))
        if rejected:
            diag.append("Похожи на матчи/концерты, но площадки нет в списке "
                        "(добавь в HIGH_VENUES / MEDIUM_VENUES):\n" +
                        html.escape("\n".join("• " + r for r in rejected[:10])))
        if errors:
            diag.append("Ошибки:\n" + html.escape("\n".join(errors)))
        send(diag)

    if errors:
        print("\n".join(errors), file=sys.stderr)
        sys.exit(1)  # GitHub пришлёт письмо о падении


if __name__ == "__main__":
    main()#!/usr/bin/env python3
"""Агент для таксиста: матчи, концерты и массовые события в Новосибирске
на сегодня и завтра -> личное сообщение в Telegram.

Источники: Афиша.ру, Кассы.ру (nsk.kassy.ru), сайт ВК «Локомотив» (домашние
матчи), публичные Telegram-каналы (по желанию), ручной файл manual.json.
Спектакли, детские и прочая «мелочь» отбрасываются.

Режимы (переменная MODE):
  morning - дайджест на сегодня и завтра (по умолчанию)
  evening - только сегодняшний вечер, молчит, если нечего показать
"""
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# ───────────────────────── НАСТРОЙКИ (правь здесь) ─────────────────────────

# Площадки, где событие даёт ВЫСОКИЙ спрос (подстрока, строчными буквами;
# дефисы с пробелами вокруг при сравнении схлопываются: «Сибирь - Арена» = «сибирь-арена»)
HIGH_VENUES = [
    "сибирь-арена", "сибирь арена", "ледовый дворец", "экспоцентр",
    "центральный стадион", "спартак",
]
# Площадки со СРЕДНИМ спросом
MEDIUM_VENUES = [
    "горького", "филармони", "железнодорожников", "октябрьской революции",
    "центральный парк", "площадь ленина", "локомотив-арена", "маяковского",
]
# Публичные Telegram-каналы с афишей города (имя без @). Пусто = не используем.
TG_CHANNELS = []

# Слова в названии, по которым событие выбрасываем
EXCLUDE = ["мастер-класс", "лекци", "экскурси", "выставк", "кинопоказ",
           "воркшоп", "квиз", "спектакл"]
# Разделы Афиши (первая часть ссылки), которые не берём
SKIP_SECTIONS = {"exhibition", "excursion", "movie", "cinema", "museum",
                 "performance", "musical", "kids"}
# Подсказка типа события по разделу Афиши
SECTION_KIND = {"concert": "концерт", "standup": "шоу", "sport": "матч",
                "sports": "матч", "festival": "праздник"}
# Разделы Кассы.ру, которые берём (остальное - театр, детские, музеи... - мимо)
KASSY_CATS = {"koncerty-i-shou": "концерт", "sport": "матч", "filarmoniya": "концерт"}

# Тип события: (название, ключевые слова)
KINDS = [
    ("хоккей", ["хоккей", "кхл", "хк сибирь", "хк «сибирь»"]),
    ("футбол", ["футбол"]),
    ("баскетбол", ["баскетбол"]),
    ("матч", ["матч", "волейбол", "гандбол", "регби", "турнир", "кубок",
              "чемпионат", "бокс", "мма", "единоборств"]),
    ("концерт", ["концерт", "гастроли", "оркестр", "выступление", "тур "]),
    ("шоу", ["шоу", "представление", "цирк", "стендап", "стенд-ап"]),
    ("праздник", ["фестиваль", "ярмарка", "праздник", "масленица", "салют",
                  "день города", "ёлк", "елк", "новогодн"]),
]
# Примерная длительность в минутах (для оценки времени разъезда)
DURATION = {"хоккей": 150, "футбол": 120, "баскетбол": 120, "матч": 120,
            "концерт": 130, "шоу": 120, "праздник": 180, "событие": 120}
EMOJI = {"хоккей": "🏒", "футбол": "⚽", "баскетбол": "🏀", "матч": "🏆",
         "концерт": "🎤", "шоу": "🎭", "праздник": "🎉", "событие": "📍"}
EXIT_WINDOW_MIN = 60  # сколько минут после конца события считаем «разъездом»

# Названия соперников волейбольного «Локомотива» по имени картинки на сайте клуба
LOKO_OPP = {
    "belogore": "Белогорье", "dinamo": "Динамо", "zenit": "Зенит (СПб)",
    "zenit-kazan": "Зенит-Казань", "kuzbass": "Кузбасс", "nova": "Нова",
    "dinamo-lo": "Динамо-ЛО", "iaroslavich": "Ярославич", "gorkii": "Горький",
    "fakel-iamal": "Факел Ямал", "gazprom-iugra": "Газпром-Югра",
    "dinamo-ural": "Динамо-Урал", "orenburzhe": "Оренбуржье", "mgtu": "МГТУ",
}

# ──────────────────────────────── ТЕХНИЧЕСКОЕ ───────────────────────────────

NSK = timezone(timedelta(hours=7))  # Новосибирск, без перехода на летнее время
TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")
MODE = os.environ.get("MODE", "morning")
DRY_RUN = os.environ.get("DRY_RUN") == "1"
MANUAL_RUN = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "ru-RU,ru;q=0.9",
}
TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
DIAG = []  # строки диагностики по страницам источников

MON = "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
MONTHS = {m: i + 1 for i, m in enumerate(MON.split("|"))}
MONTH_SLUG = ["yanvarya", "fevralya", "marta", "aprelya", "maya", "iyunya",
              "iyulya", "avgusta", "sentyabrya", "oktyabrya", "noyabrya", "dekabrya"]


def mk(src, title, place, start, end=None, url="", text="",
       time_known=True, level=None, hint=None):
    return {"src": src, "title": (title or "").strip(), "place": (place or "").strip(),
            "start": start, "end": end, "url": url or "", "text": text or "",
            "time_known": time_known, "level": level, "hint": hint}


def flatten(html_text, sep="\n", imgs=False):
    """HTML -> текст, где каждая ссылка превращена в [текст](адрес).
    imgs=True: картинки с alt превращаются в §alt§."""
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    if imgs:
        for img in list(soup.find_all("img", alt=True)):
            try:
                img.replace_with(f"§{img['alt']}§")
            except ValueError:
                continue
    for a in list(soup.find_all("a", href=True)):
        label = a.get_text(" ", strip=True).replace("\n", " ")
        try:
            a.replace_with(f"[{label}]({a['href']})")
        except ValueError:
            continue
    return soup.get_text(sep, strip=True)


def make_dt(day, mon_name, year, hh, mm, day0):
    """Дата из кусочков; без года - ближайший подходящий. None, если дата кривая."""
    try:
        y = int(year) if year else day0.year
        start = datetime(y, MONTHS[mon_name], int(day), hh, mm, tzinfo=NSK)
        if not year and start < day0 - timedelta(days=60):
            start = start.replace(year=y + 1)
        return start
    except (ValueError, KeyError):
        return None


def fetch_pages(label, urls, parse, day0, win_end, need_cards=True):
    """Скачивает страницы, разбирает parse(html, day0) -> (события, карточек, всего)."""
    out, ok_pages, matched_total = [], 0, 0
    for i, url in enumerate(urls):
        if i:
            time.sleep(1)
        path = re.sub(r"^https?://[^/]+", "", url) or "/"
        try:
            r = requests.get(url, headers=UA, timeout=30)
        except requests.RequestException as ex:
            DIAG.append(f"{label} {path}: нет соединения ({type(ex).__name__})")
            continue
        if r.status_code != 200:
            DIAG.append(f"{label} {path}: HTTP {r.status_code}")
            continue
        ok_pages += 1
        evs, matched, total = parse(r.text, day0)
        matched_total += matched
        in_win = [e for e in evs if day0 <= e["start"] < win_end]
        out += in_win
        DIAG.append(f"{label} {path}: карточек {matched}" +
                    (f" (всего на сайте {total})" if total else "") +
                    f", в окне {len(in_win)}")
    if ok_pages == 0:
        raise RuntimeError(f"{label}: ни одна страница не открылась")
    if need_cards and matched_total == 0:
        raise RuntimeError(f"{label}: страницы открылись, но карточек событий не найдено "
                           "(формат сайта мог измениться)")
    return out


# ───────────────────────────────── АФИША.РУ ────────────────────────────────

# Ссылка на карточку события: /concert/nazvanie-123456/ (не /novosibirsk/...)
EVENT_HREF = re.compile(r"^(?:https://www\.afisha\.ru)?/([a-z_\-]+)/[a-z0-9_\-]+-\d+/?$")
# Карточка в «плоском» тексте: [Название](ссылка) / жанр / «27 ноября в 20:00,» / [Площадка](ссылка)
AFISHA_RE = re.compile(
    r"\[(?P<title>[^\]\n]+)\]\((?P<href>[^)\n]+)\)\n"
    r"(?P<mid>(?:[^\n\[]+\n){1,2})"
    r"\[(?P<venue>[^\]\n]+)\]\((?P<vhref>[^)\n]+)\)")
WHEN_RE = re.compile(
    r"(?P<days>\d{1,2}(?:\s*(?:,|и)\s*\d{1,2})*)\s+(?P<mon>" + MON + r")"
    r"(?:\s+(?P<year>\d{4}))?(?:\s+в\s+(?P<hh>\d{1,2}):(?P<mm>\d{2}))?")


def afisha_urls(day0):
    base = "https://www.afisha.ru/novosibirsk/events/"
    urls = []
    for i in (0, 1):
        d = day0 + timedelta(days=i)
        slug = f"{d.day:02d}-{MONTH_SLUG[d.month - 1]}"
        urls += [f"{base}{slug}/concerts/", f"{base}{slug}/"]
    urls.append("https://www.afisha.ru/novosibirsk/sports/")
    return urls


def parse_when(line, day0):
    """'27 ноября в 20:00,' -> [(datetime, время_известно)]. Диапазоны 'до ...' пропускаем."""
    low = line.lower().strip().rstrip(",").strip()
    if low.startswith("до "):
        return []
    m = WHEN_RE.search(low)
    if not m:
        return []
    hh = int(m["hh"]) if m["hh"] else None
    res = []
    for d in re.findall(r"\d{1,2}", m["days"]):
        start = make_dt(d, m["mon"], m["year"], hh if hh is not None else 12,
                        int(m["mm"]) if m["mm"] else 0, day0)
        if start:
            res.append((start, hh is not None))
    return res


def parse_afisha(html_text, day0):
    text = flatten(html_text)
    tm = re.search(r"Показать еще\s+\d+\s+из\s+(\d+)", text)
    total = int(tm.group(1)) if tm else None
    events, matched = [], 0
    for m in AFISHA_RE.finditer(text):
        hm = EVENT_HREF.match(m["href"])
        if not hm or "/novosibirsk/" not in m["vhref"]:
            continue
        section = hm.group(1)
        matched += 1
        if section in SKIP_SECTIONS:
            continue
        lines = [ln.strip() for ln in m["mid"].split("\n") if ln.strip()]
        genre = lines[0] if len(lines) > 1 else ""
        href = m["href"]
        url = href if href.startswith("http") else "https://www.afisha.ru" + href
        for start, known in parse_when(lines[-1], day0):
            events.append(mk("Афиша.ру", m["title"], m["venue"], start, None, url,
                             genre, time_known=known, hint=SECTION_KIND.get(section)))
    return events, matched, total


def fetch_afisha(day0, win_end):
    return fetch_pages("Афиша", afisha_urls(day0), parse_afisha, day0, win_end)


# ───────────────────────────────── КАССЫ.РУ ────────────────────────────────

# [Название](ссылка) — [Раздел](..) [Площадка](/venue/..), [Зал](..), 29 ноября 2026 19:00
KASSY_RE = re.compile(
    r"\[(?P<title>[^\]]+)\]\((?P<href>https?://[a-z0-9\-]+\.kassy\.ru/events/(?P<cat>[a-z0-9\-]+)/[0-9\-]+/?)\)"
    r"\s+[—–-]\s+\[[^\]]+\]\([^)]*\)\s+"
    r"\[(?P<venue>[^\]]+)\]\((?P<vhref>[^)]*/venue/[^)]*)\)"
    r"(?:\s*,\s*\[[^\]]+\]\([^)]*\))?"
    r"\s*,\s*(?P<day>\d{1,2})\s+(?P<mon>" + MON + r")\s+(?P<year>\d{4})"
    r"\s+(?P<hh>\d{1,2}):(?P<mm>\d{2})")


def parse_kassy(html_text, day0):
    text = flatten(html_text, sep=" ")
    events, matched = [], 0
    for m in KASSY_RE.finditer(text):
        matched += 1
        hint = KASSY_CATS.get(m["cat"])
        if not hint:
            continue
        start = make_dt(m["day"], m["mon"], m["year"], int(m["hh"]), int(m["mm"]), day0)
        if start:
            events.append(mk("Кассы.ру", m["title"], m["venue"], start, None,
                             m["href"], "", hint=hint))
    return events, matched, None


def fetch_kassy(day0, win_end):
    base = "https://nsk.kassy.ru"
    return fetch_pages("Кассы", [f"{base}/", f"{base}/events/range-today/",
                                 f"{base}/events/sport/"],
                       parse_kassy, day0, win_end)


# ────────────────────── ВОЛЕЙБОЛЬНЫЙ «ЛОКОМОТИВ» (сайт клуба) ──────────────────

# Блок «Календарь игр»: город / турнир / «29 ноября 2026» / «19:00»
LOKO_RE = re.compile(
    r"(?m)^(?P<city>[^\n§\[]+)\n(?P<tour>(?:Чемпионат|Кубок|Суперкубок|Спартакиада|Лига)[^\n]*)\n"
    r"(?P<day>\d{1,2})\s+(?P<mon>" + MON + r")\s+(?P<year>\d{4})"
    r"(?:\n(?P<hh>\d{1,2}):(?P<mm>\d{2}))?$")


def parse_loko(html_text, day0):
    text = flatten(html_text, imgs=True)
    if "Календарь игр" not in text:
        raise RuntimeError("Локомотив: на странице нет блока «Календарь игр» (формат мог измениться)")
    events, matched, prev_end = [], 0, 0
    for m in LOKO_RE.finditer(text):
        matched += 1
        segment = text[prev_end:m.start()]
        prev_end = m.end()
        if m["city"].strip() != "Новосибирск":
            continue  # выезд
        slugs = [s for s in re.findall(r"§([a-z0-9\-]+)§", segment) if s != "lokomotiv"]
        opp = LOKO_OPP.get(slugs[-1], slugs[-1]) if slugs else "соперник"
        hh = int(m["hh"]) if m["hh"] else None
        start = make_dt(m["day"], m["mon"], m["year"], hh if hh is not None else 12,
                        int(m["mm"]) if m["mm"] else 0, day0)
        if start:
            events.append(mk("Локомотив", f"Волейбол: Локомотив — {opp}", "Локомотив-Арена",
                             start, None, "https://www.lokovolley.com/", m["tour"],
                             time_known=hh is not None, hint="матч"))
    return events, matched, None


def fetch_loko(day0, win_end):
    return fetch_pages("Локомотив", ["https://www.lokovolley.com/"], parse_loko,
                       day0, win_end, need_cards=False)


# ──────────────────────────── ДРУГИЕ ИСТОЧНИКИ ─────────────────────────────

def fetch_tg(day0):
    if not TG_CHANNELS:
        return []
    out = []
    for ch in TG_CHANNELS:
        r = requests.get(f"https://t.me/s/{ch}", headers=UA, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"t.me/s/{ch}: HTTP {r.status_code}")
        soup = BeautifulSoup(r.text, "html.parser")
        for m in soup.select("div.tgme_widget_message"):
            body = m.select_one(".tgme_widget_message_text")
            post = m.get("data-post")
            if not body or not post:
                continue
            text = body.get_text(" ", strip=True)
            low = text.lower()
            for i, word in ((0, "сегодня"), (1, "завтра")):
                day = day0 + timedelta(days=i)
                if day.strftime("%d.%m") in low or word in low:
                    tm = TIME_RE.search(text)
                    start = day.replace(hour=int(tm[1]) if tm else 12,
                                        minute=int(tm[2]) if tm else 0)
                    out.append(mk("Telegram", text[:100], "", start, None,
                                  f"https://t.me/{post}", text, time_known=bool(tm)))
                    break
    return out


def fetch_manual():
    """Ручные события из manual.json (например, домашние матчи из расписания клуба)."""
    p = Path("manual.json")
    if not p.exists():
        return []
    out = []
    for m in json.loads(p.read_text(encoding="utf-8")):
        start = datetime.strptime(f"{m['date']} {m.get('time', '19:00')}",
                                  "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        end = None
        if m.get("end"):
            end = datetime.strptime(f"{m['date']} {m['end']}",
                                    "%Y-%m-%d %H:%M").replace(tzinfo=NSK)
        out.append(mk("manual", m.get("title", ""), m.get("place", ""), start, end,
                      m.get("url", ""), "", level=m.get("level", "high")))
    return out


# ───────────────────────────────── ФИЛЬТР ──────────────────────────────────

def norm(s):
    """Строчные буквы, дефисы с пробелами вокруг схлопнуты: «Сибирь - Арена» -> «сибирь-арена»."""
    return re.sub(r"\s*[-–]\s*", "-", s.lower())


def detect_kind(ev):
    title = ev["title"].lower()
    text = ev["text"][:300].lower()
    for name, words in KINDS:
        if any(w in title or w in text for w in words):
            return name
    return ev.get("hint") or "событие"


def classify(ev):
    """Возвращает ((тип, уровень), '') или (None, причина отказа)."""
    title = ev["title"].lower()
    if any(w in title for w in EXCLUDE):
        return None, "исключено"
    level = ev["level"]
    if not level:
        hay = norm(ev["place"]) or norm(f"{title} {ev['text'][:200]}")
        if any(v in hay for v in HIGH_VENUES):
            level = "high"
        elif any(v in hay for v in MEDIUM_VENUES):
            level = "medium"
    if not level:
        return None, "площадка не в списке"
    kind = detect_kind(ev)
    if kind == "событие" and level == "medium":
        return None, "тип не подходит"
    return (kind, level), ""


def estimate_end(ev):
    if ev["end"]:
        return ev["end"], False
    return ev["start"] + timedelta(minutes=DURATION[ev["kind"]]), True


# ───────────────────────────────── ОТПРАВКА ────────────────────────────────

def fmt_event(ev):
    end, est = estimate_end(ev)
    out_to = end + timedelta(minutes=EXIT_WINDOW_MIN)
    title = html.escape(ev["title"][:100])
    place = html.escape(ev["place"]) if ev["place"] else "площадка не указана"
    t = f"{ev['start']:%H:%M}" + ("" if ev["time_known"] else " (время уточнить)")
    level = "🔥 Спрос: высокий" if ev["level"] == "high" else "🟡 Спрос: средний"
    lines = [
        f"{EMOJI[ev['kind']]} <b>{title}</b>",
        f"🕒 {t} · 📍 {place}",
        f"🚕 разъезд ≈ {end:%H:%M}–{out_to:%H:%M}" + (" (оценка)" if est else ""),
        level,
    ]
    if ev["url"]:
        lines.append(f'<a href="{html.escape(ev["url"], quote=True)}">ссылка</a>')
    return "\n".join(lines)


def split_blocks(blocks, limit=3800):
    chunks, cur = [], ""
    for b in blocks:
        if cur and len(cur) + len(b) + 2 > limit:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n\n{b}" if cur else b
    if cur:
        chunks.append(cur)
    return chunks


def send(blocks):
    for chunk in split_blocks(blocks):
        if DRY_RUN:
            print(chunk, "\n" + "-" * 40)
            continue
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                json={"chat_id": TG_CHAT_ID, "text": chunk, "parse_mode": "HTML",
                      "disable_web_page_preview": True},
                timeout=30)
        except requests.RequestException:
            raise RuntimeError("Telegram: сетевая ошибка") from None
        if not r.ok:
            raise RuntimeError(f"Telegram: HTTP {r.status_code} {r.text[:200]}")


# ────────────────────────────────── ГЛАВНОЕ ────────────────────────────────

def main():
    if not DRY_RUN and not (TG_TOKEN and TG_CHAT_ID):
        sys.exit("Не заданы секреты TG_TOKEN и TG_CHAT_ID")

    now = datetime.now(NSK)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    win_end = day0 + timedelta(days=2)
    today, tomorrow = day0.date(), (day0 + timedelta(days=1)).date()

    raw, errors = [], []
    sources = [("Афиша.ру", lambda: fetch_afisha(day0, win_end)),
               ("Кассы.ру", lambda: fetch_kassy(day0, win_end)),
               ("Локомотив", lambda: fetch_loko(day0, win_end)),
               ("Telegram", lambda: fetch_tg(day0)),
               ("manual.json", fetch_manual)]
    for name, fn in sources:
        try:
            raw += fn()
        except Exception as ex:  # один упавший источник не должен ронять остальные
            errors.append(f"{name}: {ex}")

    events, rejected, seen, uniq = [], [], set(), []
    for ev in raw:
        if not (day0 <= ev["start"] < win_end):
            continue
        key = (ev["title"].lower(), ev["start"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(ev)
        res, why = classify(ev)
        if res is None:
            if why == "площадка не в списке" and detect_kind(ev) != "событие":
                rejected.append(f"{ev['title'][:60]} — {ev['place'] or '?'}")
            continue
        ev["kind"], ev["level"] = res
        events.append(ev)
    events.sort(key=lambda e: e["start"])

    if MODE == "evening":
        events = [e for e in events if e["start"].date() == today and
                  estimate_end(e)[0] + timedelta(minutes=EXIT_WINDOW_MIN) > now]
        if events:
            send(["🌆 <b>Сегодня вечером</b>"] + [fmt_event(e) for e in events])
    else:
        blocks = ["🚕 <b>Спрос на сегодня и завтра</b>"]
        for label, d in (("Сегодня", today), ("Завтра", tomorrow)):
            items = [e for e in events if e["start"].date() == d]
            if items:
                blocks.append(f"📅 <b>{label}, {d:%d.%m}</b>")
                blocks += [fmt_event(e) for e in items]
        if not events:
            blocks.append("Крупных событий не нашёл.")
        if errors:
            blocks.append("⚠️ Часть источников не ответила, данные неполные:\n" +
                          html.escape("\n".join(errors)))
        send(blocks)

    if MANUAL_RUN:  # диагностика только при ручном запуске
        per_src = {}
        for ev in uniq:
            per_src[ev["src"]] = per_src.get(ev["src"], 0) + 1
        per_src_txt = ", ".join(f"{k}: {v}" for k, v in per_src.items()) or "ничего"
        diag = ["ℹ️ <b>Диагностика (ручной запуск)</b>",
                f"Уникальных событий на сегодня-завтра: {len(uniq)} ({html.escape(per_src_txt)})",
                f"Прошли фильтр: {len(events)}"]
        if DIAG:
            diag.append("Страницы источников:\n" + html.escape("\n".join(DIAG)))
        sample = uniq[:8]
        if sample:
            diag.append("Как разобраны первые карточки:\n" + html.escape("\n".join(
                f"• {e['src']}: {e['title'][:34]} | {e['place'][:22]} | {e['start']:%d.%m %H:%M}"
                for e in sample)))
        if rejected:
            diag.append("Похожи на матчи/концерты, но площадки нет в списке "
                        "(добавь в HIGH_VENUES / MEDIUM_VENUES):\n" +
                        html.escape("\n".join("• " + r for r in rejected[:10])))
        if errors:
            diag.append("Ошибки:\n" + html.escape("\n".join(errors)))
        send(diag)

    if errors:
        print("\n".join(errors), file=sys.stderr)
        sys.exit(1)  # GitHub пришлёт письмо о падении


if __name__ == "__main__":
    main()
