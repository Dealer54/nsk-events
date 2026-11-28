#!/usr/bin/env python3
"""Проверка: какие источники доступны с серверов GitHub. Только ручной запуск.
Результат приходит в Telegram и пишется в лог запуска."""
import os
import re
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

NSK = timezone(timedelta(hours=7))
MONTH_SLUG = ["yanvarya", "fevralya", "marta", "aprelya", "maya", "iyunya",
              "iyulya", "avgusta", "sentyabrya", "oktyabrya", "noyabrya", "dekabrya"]
BROWSER = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "ru-RU,ru;q=0.9",
}
PROTECTION = ("captcha", "smartcaptcha", "just a moment", "access denied")

today = datetime.now(NSK)
SLUG = f"{today.day:02d}-{MONTH_SLUG[today.month - 1]}"

# (название, url, текст, который должен быть в ответе)
TESTS = [
    ("контроль: example.com", "https://example.com", "Example"),
    ("контроль: Telegram web", "https://t.me/s/telegram", "tgme"),
    ("Афиша.ру: концерты сегодня",
     f"https://www.afisha.ru/novosibirsk/events/{SLUG}/concerts/", "/concert/"),
    ("Афиша.ру: спорт", "https://www.afisha.ru/novosibirsk/sports/", "Новосибирск"),
    ("Кассы.ру: главная", "https://nsk.kassy.ru/", "kassy.ru/events/"),
    ("Кассы.ру: сегодня", "https://nsk.kassy.ru/events/range-today/", "kassy.ru/events/"),
    ("Кассы.ру: спорт", "https://nsk.kassy.ru/events/sport/", "kassy.ru"),
    ("Локомотив (волейбол): сайт клуба", "https://www.lokovolley.com/", "Календарь игр"),
    ("Экспоцентр Новосибирск: novosibexpo.ru", "https://www.novosibexpo.ru/", "Экспоцентр"),
    ("ХК Сибирь: hcsibir.ru", "https://hcsibir.ru/", "Сибирь"),
]
# Страницы, у которых нужно показать ссылки на календарь/афишу (ищем, где лежат события)
LINK_HUNT = ["https://www.novosibexpo.ru/", "https://hcsibir.ru/"]
LINK_WORDS = ("event", "calendar", "afisha", "meropr", "match", "schedule", "kalendar",
              "выстав", "афиш", "календар", "мероприят", "матч", "расписан")


def check(name, url, needle):
    try:
        r = requests.get(url, headers=BROWSER, timeout=20)
    except requests.RequestException as ex:
        return f"❌ {name}: нет соединения ({type(ex).__name__})"
    body = r.text or ""
    ok = r.status_code == 200 and needle in body
    line = f"{'✅' if ok else '❌'} {name}: HTTP {r.status_code}, {len(body) // 1024} КБ"
    if not ok:
        if r.status_code == 200 and any(w in body.lower() for w in PROTECTION):
            line += ", похоже на капчу/защиту"
        elif r.status_code == 200:
            line += ", ожидаемого текста нет"
    else:
        m = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
        if m:
            line += " · " + re.sub(r"\s+", " ", m.group(1)).strip()[:70]
    return line


def hunt_links(url):
    """Ссылки на странице, похожие на календарь/афишу/расписание."""
    try:
        r = requests.get(url, headers=BROWSER, timeout=20)
        if r.status_code != 200:
            return f"{url}: HTTP {r.status_code}"
        soup = BeautifulSoup(r.text, "html.parser")
    except requests.RequestException as ex:
        return f"{url}: нет соединения ({type(ex).__name__})"
    found, seen = [], set()
    for a in soup.find_all("a", href=True):
        text = re.sub(r"\s+", " ", a.get_text(" ", strip=True))[:40]
        href = a["href"]
        if href in seen or not text:
            continue
        if any(w in (href + " " + text).lower() for w in LINK_WORDS):
            seen.add(href)
            found.append(f"• {text} → {href[:90]}")
    return f"Ссылки на {url}:\n" + ("\n".join(found[:14]) if found else "ничего похожего")


def send(text):
    print(text)
    token, chat = os.environ.get("TG_TOKEN"), os.environ.get("TG_CHAT_ID")
    if token and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text[:4000],
                                "disable_web_page_preview": True}, timeout=30)
        except requests.RequestException:
            print("Не удалось отправить отчёт в Telegram")


def main():
    lines = [check(*t) for t in TESTS]
    send("🔎 Проверка источников с серверов GitHub\n\n" + "\n".join(lines))
    send("🔗 Где искать события на сайтах\n\n" + "\n\n".join(hunt_links(u) for u in LINK_HUNT))


if __name__ == "__main__":
    main()
