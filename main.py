"""Shirinlik do'koni: Telegram bot + mini app (bitta dastur).

Ishga tushirish:  python main.py
Sozlamalar .env faylida, mahsulot va narxlar products.json faylida.
"""
import asyncio
import base64
import binascii
import json
import logging
import math
import os
import re
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from html import escape
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (BotCommand, BotCommandScopeChat, BufferedInputFile, CallbackQuery, FSInputFile,
                           InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, LabeledPrice, MenuButtonWebApp, Message,
                           PreCheckoutQuery, ReplyKeyboardMarkup, ReplyKeyboardRemove, WebAppInfo)
from aiogram.utils.web_app import safe_parse_webapp_init_data
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import ClientSession, ClientTimeout, web
from dotenv import load_dotenv

sys.modules.setdefault("main", sys.modules[__name__])   # admin.py shu modulni «main» deb chaqiradi
BASE = Path(__file__).parent
load_dotenv(BASE / ".env")

TOKEN = os.getenv("BOT_TOKEN", "").strip()
# Render manzilni RENDER_EXTERNAL_URL orqali o'zi beradi
URL = (os.getenv("WEBAPP_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
ADMIN = os.getenv("ADMIN_CHAT_ID", "").strip().strip("0") and os.getenv("ADMIN_CHAT_ID", "").strip()  # 0 = hali ulanmagan
ADMIN_IDS = {x for x in re.split(r"[,\s]+", os.getenv("ADMIN_IDS", "")) if x}  # panelga kiradigan qo'shimcha odamlar
PORT = int(os.getenv("PORT", "8080"))
PING_MINUTES = float(os.getenv("PING_MINUTES") or 10)  # server o'zini shuncha daqiqada bir uyg'otadi
MODE = os.getenv("BOT_MODE", "webhook").strip()       # webhook yoki polling
PAY_TOKEN = os.getenv("PAYMENT_TOKEN", "").strip()    # BotFather -> Payments: Click yoki Payme tokeni
PAY_MINUTES = 30                                      # shu vaqtda to'lanmasa, buyurtma bekor bo'ladi
DB_PATH = os.getenv("DB_PATH", str(BASE / "orders.db"))

TASHKENT = timezone(timedelta(hours=5))
log = logging.getLogger("tortbot")
router = Router()

# holat: (o'zbekcha tugma, ruscha tugma, o'zbekcha xabar, ruscha xabar)
STATUS = {
    "ok": ("✅ Qabul qilindi", "✅ Принят", "Buyurtmangiz qabul qilindi. Belgilangan kunga tayyorlaymiz.",
           "Ваш заказ принят. Приготовим к назначенному дню."),
    "ready": ("🎂 Tayyor", "🎂 Готов", "Buyurtmangiz tayyor bo'ldi.", "Ваш заказ готов."),
    "way": ("🚗 Yo'lda", "🚗 В пути", "Buyurtmangiz yo'lga chiqdi.", "Ваш заказ в пути."),
    "done": ("🎉 Topshirildi", "🎉 Вручён", "Buyurtmangiz topshirildi. Yoqimli ishtaha!",
             "Ваш заказ вручён. Приятного аппетита!"),
    "no": ("❌ Rad etildi", "❌ Отклонён", "Afsuski, bu buyurtmani bajara olmaymiz. Do'kon siz bilan bog'lanadi.",
           "К сожалению, мы не сможем выполнить этот заказ. Магазин свяжется с вами."),
}
PAY = {"cash": ("Naqd, olganda", "Наличными при получении"), "card": ("Karta bilan, olganda", "Картой при получении"),
       "online": ("Onlayn", "Онлайн")}


# ---------- tillar: uz (lotin), cyr (kirill), ru ----------
LANGS = ("uz", "cyr", "ru")
_CYR = dict(zip("abdefghijklmnopqrstuvxyzcw", "абдефгҳижклмнопқрстувхйзцв"))


def cyr(text: str) -> str:
    """O'zbekcha lotin yozuvini kirillga o'giradi."""
    def word(m: re.Match) -> str:
        w = m[0]
        if w[0] in "</" or w in ("Click", "Payme", "VIP"):   # <b> teglari va /buyruqlar o'zgarmaydi
            return w
        out = w
        for a, b in (("yo'", "йў"), ("o'", "ў"), ("g'", "ғ"), ("sh", "ш"), ("ch", "ч"),
                     ("yo", "ё"), ("yu", "ю"), ("ya", "я"), ("ye", "е")):
            out = re.sub(a, lambda x, b=b: b.capitalize() if x[0][0].isupper() else b, out, flags=re.I)
        out = re.sub(r"^e", "э", re.sub(r"^E", "Э", out)).replace("'", "ъ")
        return "".join(_CYR.get(c) or (_CYR[c.lower()].upper() if c.lower() in _CYR else c) for c in out)
    return re.sub(r"<[^>]*>|/[a-z]+|[A-Za-z][A-Za-z']*", word, re.sub(r"[‘’`ʻʼ]", "'", text))


def tr(lang: str, uz: str, ru: str) -> str:
    return ru if lang == "ru" else cyr(uz) if lang == "cyr" else uz


def named(x: dict, lang: str, key: str = "name") -> str:
    return tr(lang, x[key], x.get(key + "_ru") or x[key])


# ---------- ma'lumotlar ----------
def shop() -> dict:
    """Do'kon ma'lumoti. Egasi admin panelda biror narsani saqlagan bo'lsa bazadan, aks holda products.json dan."""
    return json.loads(kv("shop") or (BASE / "products.json").read_text(encoding="utf-8"))


def kv(key: str, value: str | None = None) -> str | None:
    """Kichik sozlamalar: value berilsa yozadi, berilmasa o'qiydi."""
    if value is not None:
        query("INSERT INTO kv(k, v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", key, value)
        return value
    row = query("SELECT v FROM kv WHERE k=?", key)
    return row[0]["v"] if row else None


def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, user_id INTEGER, "
                "created TEXT, day TEXT, total INTEGER, status TEXT, body TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, phone TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS photos(id TEXT PRIMARY KEY, data BLOB)")
    # eski bazaga yangi ustunlar
    for table, cols in (("orders", ("data TEXT", "pay TEXT", "paid INTEGER DEFAULT 0", "photo BLOB", "msg INTEGER", "reminded INTEGER DEFAULT 0")), ("users", ("lang TEXT", "lat REAL", "lng REAL"))):
        have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        for c in cols:
            if c.split()[0] not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {c}")
    return con


changes = 0      # bazaga har yozilganda oshadi: zaxira nusxa shunga qarab yangilanadi


def query(sql: str, *args) -> list[sqlite3.Row]:
    global changes
    if not sql.startswith("SELECT"):
        changes += 1
    con = db()
    try:
        with con:
            return con.execute(sql, args).fetchall()
    finally:
        con.close()


def som(n: int, lang: str = "uz") -> str:
    return f"{n:,}".replace(",", " ") + " " + tr(lang, "so'm", "сум")


def lang_of(uid: int) -> str:
    row = query("SELECT lang FROM users WHERE id=?", uid)
    return row[0]["lang"] if row and row[0]["lang"] in LANGS else "uz"


def save_lang(uid: int, lang) -> None:
    if lang in LANGS:
        query("INSERT INTO users(id, lang) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET lang=excluded.lang", uid, lang)


def now() -> datetime:
    return datetime.now(TASHKENT)


# ---------- yetkazish narxi ----------
def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Ikki nuqta orasi, to'g'ri chiziq bo'yicha."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def inside(lat: float, lng: float, points: list) -> bool:
    """Nuqta hudud chegarasi ichidami."""
    ok = False
    for i, (a, b) in enumerate(points):
        c, d = points[i - 1]
        if (a > lat) != (c > lat) and lng < (d - b) * (lat - a) / (c - a) + b:
            ok = not ok
    return ok


def delivery_price(s: dict, lat: float, lng: float) -> tuple[int, float] | None:
    """(narx, km) eng yaqin filialdan. Juda uzoq bo'lsa None. zones bo'lsa, ichida bepul, tashqarida har km pullik."""
    d = s["delivery"]
    km = math.floor(min(distance_km(b["lat"], b["lng"], lat, lng) for b in s["branches"]) * 10 + 0.5) / 10
    zones = d.get("zones") or []
    if any(inside(lat, lng, z["points"]) for z in zones):
        return 0, km
    if km > d["max_km"]:
        return None
    if zones:
        return max(1, math.ceil(km)) * d["per_km"], km
    return max(0, math.ceil(round((km - d["free_km"]) * 10) / 10)) * d["per_km"], km


# ---------- buyurtmani tekshirish ----------
class BadOrder(Exception):
    """Mijozga ko'rsatiladigan xato: o'zbekcha va ruscha."""


def digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def build_order(data: dict) -> dict:
    """Mini appdan kelgan ma'lumotni tekshiradi. Narx faqat products.json dan olinadi."""
    s = shop()
    goods = {g["id"]: g for g in s["goods"]}
    raw = data.get("items")
    if not isinstance(raw, list) or not raw or len(raw) > 50:
        raise BadOrder("Savat bo'sh.", "Корзина пуста.")
    gone = BadOrder("Savatdagi mahsulot yoki porsiya endi sotuvda yo'q. Savatni yangilang.",
                    "Товара или порции из корзины больше нет. Обновите корзину.")
    items, total = [], 0
    for it in raw:
        g = goods.get(str(it.get("id"))) if isinstance(it, dict) else None
        if g is None:
            raise gone
        if g.get("off"):
            raise BadOrder(f"«{g['name']}» tugagan. Uni savatdan olib tashlang.", f"«{g.get('name_ru') or g['name']}» закончился. Уберите его из корзины.")
        q = it.get("q")
        if type(q) is not int or not 1 <= q <= 50:
            raise BadOrder("Mahsulot soni 1 dan 50 gacha bo'lsin.", "Количество должно быть от 1 до 50.")
        picked = {}
        for key, options in (("size", g.get("sizes")), ("fill", g.get("fills"))):
            if options:
                picked[key] = next((o for o in options if o["id"] == str(it.get(key))), None)
                if picked[key] is None:
                    raise gone
        price = picked["size"]["price"] if "size" in picked else g["price"]
        items.append({"id": g["id"], "q": q, "sum": price * q, "name": g["name"], "name_ru": g.get("name_ru"),
                      "options": [{"name": o["name"], "name_ru": o.get("name_ru")} for o in picked.values()],
                      "size": it.get("size") if "size" in picked else None,
                      "fill": it.get("fill") if "fill" in picked else None,
                      "text": " ".join(str(it.get("text") or "").split())[:40] if g.get("text") else ""})
        total += price * q

    def text(key: str, limit: int) -> str:
        return str(data.get(key) or "").strip()[:limit]

    s_phone2 = s.get("phone2_required")
    name, phone, phone2 = text("name", 60), text("phone", 25), text("phone2", 25)
    if not name:
        raise BadOrder("Ismingizni yozing.", "Напишите ваше имя.")
    if not 9 <= len(digits(phone)) <= 15:
        raise BadOrder("Telefon raqamingizni to'liq yozing.", "Напишите номер телефона полностью.")
    if s_phone2 and not phone2:
        raise BadOrder("Qo'shimcha raqamni ham yozing.", "Напишите второй номер.")
    if phone2 and not 9 <= len(digits(phone2)) <= 15:
        raise BadOrder("Qo'shimcha raqamni to'liq yozing yoki bo'sh qoldiring.",
                       "Напишите второй номер полностью или оставьте пустым.")
    try:
        day = date.fromisoformat(text("date", 10))
    except ValueError:
        raise BadOrder("Sanani tanlang.", "Выберите дату.") from None
    today = now().date()
    if not today < day <= today + timedelta(days=90):
        raise BadOrder("Ertadan boshlab 90 kun ichidagi sanani tanlang.", "Выберите дату: с завтрашнего дня, в пределах 90 дней.")
    delivery = data.get("delivery") is True
    if day.isoformat() in s["closed_dates"] or delivery and day.isoformat() in s["delivery"]["off_dates"]:
        raise BadOrder("Bu kuni buyurtma topshirilmaydi. Boshqa kunni tanlang.", "В этот день заказы не выдаются. Выберите другой день.")
    h = s.get("holiday")
    if h and day.isoformat() <= h["until"] and day.isoformat() not in h["delivery" if delivery else "pickup"]:
        raise BadOrder("Bayramda bu kuni ishlamaymiz. Ro'yxatdagi kunlardan tanlang.", "В праздники этот день недоступен. Выберите из списка.")
    all_day = delivery and day.isoformat() in s["delivery"].get("all_day", [])
    hour = "" if all_day else text("time", 5)      # bo'sh: kun bo'yi yetkaziladi
    if not all_day and hour not in s["hours"]:
        raise BadOrder("Soatni tanlang.", "Выберите время.")
    o = dict(items=items, name=name, phone=phone, phone2=phone2, day=day.isoformat(), hour=hour, note=text("note", 300))
    if delivery:
        o["address"], o["cnote"] = text("address", 200), text("cnote", 150)
        if not o["address"]:
            raise BadOrder("Ko'cha va uyni yozing.", "Напишите улицу и дом.")
        lat, lng = data.get("lat"), data.get("lng")
        if type(lat) not in (int, float) or type(lng) not in (int, float) or not (abs(lat) <= 90 and abs(lng) <= 180):
            raise BadOrder("Manzilni xaritada belgilang.", "Отметьте адрес на карте.")
        price = delivery_price(s, lat, lng)
        if price is None:
            raise BadOrder(f"Bu manzil uzoq: {s['delivery']['max_km']} km gacha yetkazamiz.",
                           f"Слишком далеко: доставляем до {s['delivery']['max_km']} км.")
        o.update(lat=round(lat, 6), lng=round(lng, 6), fee=price[0], km=price[1])
        total += price[0]
    else:
        b = next((b for b in s["branches"] if b["id"] == data.get("branch")), None)
        if b is None:
            raise BadOrder("Filialni tanlang.", "Выберите филиал.")
        if not b["open"] <= hour < b["close"]:
            raise BadOrder("Bu soatda filial yopiq. Boshqa soatni tanlang.", "В это время филиал закрыт. Выберите другое время.")
        o["branch"] = {k: b.get(k) for k in ("name", "name_ru", "address", "address_ru")}
    o["pay"] = data.get("pay")
    if o["pay"] not in PAY or o["pay"] == "online" and not PAY_TOKEN:
        raise BadOrder("To'lov turini tanlang.", "Выберите способ оплаты.")
    if data.get("total") != total:
        raise BadOrder("Narxlar yangilandi. Do'konni yopib, qaytadan oching.", "Цены обновились. Закройте магазин и откройте снова.")
    o["total"] = total
    return o


def read_photo(value) -> bytes | None:
    """Namuna rasm: mini app uni kichraytirib, JPEG qilib yuboradi."""
    if not value:
        return None
    try:
        raw = base64.b64decode(str(value).split(",", 1)[-1], validate=True)
    except (binascii.Error, ValueError):
        raw = b""
    if not raw.startswith(b"\xff\xd8") or len(raw) > 1_500_000:
        raise BadOrder("Rasm ochilmadi. Boshqa rasm tanlang.", "Фото не открылось. Выберите другое.")
    return raw


def order_text(o: dict, lang: str = "uz", for_shop: bool = False) -> str:
    lines = []
    for it in o["items"]:
        extra = ", ".join(named(x, lang) for x in it["options"])
        lines.append(f"• {escape(named(it, lang))}{f' ({escape(extra)})' if extra else ''} × {it['q']} = {som(it['sum'], lang)}")
        if it["text"]:
            lines.append(f"   ✍️ «{escape(it['text'])}»")
    day = date.fromisoformat(o["day"])
    if "fee" in o:
        fee = som(o["fee"], lang) if o["fee"] else tr(lang, "bepul", "бесплатно")
        lines.append(f"• {tr(lang, 'Yetkazish', 'Доставка')} ({o['km']} {tr(lang, 'km', 'км')}) = {fee}")
        place = f"📍 {escape(o['address'])}"
        if for_shop:
            place += f'\n🗺 <a href="https://maps.google.com/?q={o["lat"]},{o["lng"]}">Xaritada ochish</a>'
    else:
        place = f"🏪 {escape(named(o['branch'], lang))}: {escape(named(o['branch'], lang, 'address'))}"
    lines += [f"<b>{tr(lang, 'Jami', 'Итого')}: {som(o['total'], lang)}</b>", f"💳 {tr(lang, *PAY[o['pay']])}", "",
              f"📅 {day:%d.%m.%Y}, {o['hour'] or tr(lang, "kun bo'yi", 'в течение дня')}", f"👤 {escape(o['name'])}",
              f"📞 {escape(o['phone'])}" + (f", {escape(o['phone2'])}" if o["phone2"] else ""), place]
    if o.get("cnote"):
        lines.append(f"🚗 {tr(lang, 'Kuryerga', 'Курьеру')}: {escape(o['cnote'])}")
    if o["note"]:
        lines.append(f"💬 {escape(o['note'])}")
    return "\n".join(lines)


def status_keyboard(oid: str, uid: int) -> InlineKeyboardMarkup:
    b = [InlineKeyboardButton(text=v[0], callback_data=f"st:{k}:{oid}:{uid}") for k, v in STATUS.items()]
    return InlineKeyboardMarkup(inline_keyboard=[b[:2], b[2:4], b[4:]])


def shop_text(oid: str, uid: int, o: dict, paid: bool = False, status: str = "new") -> str:
    """Do'kon ko'radigan buyurtma xabari."""
    head = (f"🆕 <b>Yangi buyurtma №{oid}</b>" if status == "new" else f"<b>Buyurtma №{oid}</b>") + ("\n✅ <b>Onlayn to'langan</b>" if paid else "")
    phone = user(uid)["phone"]
    check = f"✅ Tasdiqlangan raqam: {escape(phone)}\n" if phone else ""
    return (f'{head}\n\n{order_text(o, for_shop=True)}\n\n{check}<a href="tg://user?id={uid}">Mijozga yozish</a>'
            + (f"\n\nHolat: {STATUS[status][0]}" if status in STATUS else ""))


async def send_to_shop(bot: Bot, oid: str, uid: int, o: dict, photo: bytes | None, paid: bool = False) -> int:
    """Buyurtmani do'kon chatiga yuboradi, xabar raqamini qaytaradi. Xabar bormasa, xato ko'taradi."""
    msg = await bot.send_message(int(ADMIN), shop_text(oid, uid, o, paid),
                                 reply_markup=status_keyboard(oid, uid), disable_web_page_preview=True)
    if photo:
        try:
            await bot.send_photo(int(ADMIN), BufferedInputFile(photo, "namuna.jpg"),
                                 caption=f"№{oid}: mijoz yuborgan namuna", reply_to_message_id=msg.message_id)
        except Exception:
            log.exception("namuna rasm bormadi")
            await bot.send_message(int(ADMIN), f"№{oid}: mijoz namuna rasm qo'shgan, lekin u yuborilmadi. Mijozdan so'rang.")
    return msg.message_id


async def tell_customer(bot: Bot, oid: str, uid: int, o: dict, paid: bool = False) -> None:
    lang = lang_of(uid)
    head = tr(lang, "Buyurtmangiz do'konga yuborildi.", "Ваш заказ отправлен в магазин.")
    if paid:
        head = tr(lang, "To'lov o'tdi. ", "Оплата прошла. ") + head
    tail = tr(lang, "Do'kon tasdiqlashi bilan shu yerga xabar keladi.", "Как только магазин подтвердит заказ, сюда придёт сообщение.")
    text = f"{head} <b>№{oid}</b>\n\n{order_text(o, lang)}\n\n{tail}"
    try:
        if len(text) <= 1000:       # animatsiya ostidagi matn 1024 belgidan oshmaydi
            try:
                await bot.send_animation(uid, FSInputFile(BASE / "web" / "img" / "rahmat.mp4"), caption=text)
                return
            except Exception:
                log.warning("animatsiya bormadi, oddiy xabar yuboriladi", exc_info=True)
        await bot.send_message(uid, text)
    except Exception:
        log.warning("mijozga tasdiq bormadi: %s", uid)


# ---------- bot ----------
# Matnlar: BotFather'ga kirmasdan shu yerda o'zgartiriladi, server ishga tushganda Telegramga yuboriladi.
ABOUT = {   # START bosilmasdan oldin bo'sh chatda ko'rinadi, 512 belgigacha
    "uz": "🍰 Tort va shirinliklarga buyurtma berish boti.\n\n"
          "Bu yerda siz:\n"
          "• shirinliklarni surati va narxi bilan ko'rasiz\n"
          "• tortning hajmini tanlaysiz\n"
          "• yetkazib berish yoki olib ketishni belgilaysiz\n"
          "• buyurtma holatini kuzatasiz\n"
          "• do'konga savol berasiz\n\n"
          "Boshlash uchun pastdagi START tugmasini bosing.",
    "ru": "🍰 Бот для заказа тортов и сладостей.\n\n"
          "Здесь вы можете:\n"
          "• посмотреть сладости с фото и ценами\n"
          "• выбрать размер торта\n"
          "• заказать доставку или самовывоз\n"
          "• следить за статусом заказа\n"
          "• задать вопрос магазину\n\n"
          "Чтобы начать, нажмите START внизу.",
}
SHORT = {"uz": "Tort va shirinliklarga buyurtma: tanlang, kunini belgilang, holatini kuzating.",   # 120 belgigacha
         "ru": "Заказ тортов и сладостей: выберите, назначьте день, следите за статусом."}
COMMANDS = {"start": ("Bosh menyu", "Главное меню"), "yordam": ("Qanday buyurtma beriladi", "Как сделать заказ"),
            "buyurtmalar": ("Buyurtmalarim", "Мои заказы"), "til": ("Tilni o'zgartirish", "Сменить язык")}
LANG_NAMES = {"uz": "O'zbekcha", "cyr": "Ўзбекча", "ru": "Русский"}


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def shop_button(lang: str) -> list[list[InlineKeyboardButton]]:
    if not URL.startswith("https://"):
        return []
    return [[InlineKeyboardButton(text=tr(lang, "🍰 Do'konni ochish", "🍰 Открыть магазин"), web_app=WebAppInfo(url=URL + "/"))]]


def page_home(lang: str, name: str = "") -> tuple[str, InlineKeyboardMarkup]:
    hello = tr(lang, "Assalomu alaykum", "Здравствуйте") + (f", {escape(name)}" if name else "")
    text = f"{hello}! 👋\n\n" + tr(
        lang,
        "Bu bot orqali tort va shirinliklarga telefon qilmasdan buyurtma berasiz.\n\n"
        "<b>Bu yerda nimalar qila olasiz:</b>\n"
        "🍰 Shirinliklarni surati va narxi bilan ko'rish\n"
        "🎂 Tort hajmini tanlash\n"
        "🚗 Yetkazib berish yoki filialdan olib ketish\n"
        "🔔 Buyurtma holati haqida xabar olish\n"
        "💬 Do'konga savol berish\n\n"
        "Boshlash uchun «Do'konni ochish» tugmasini bosing. Birinchi marta bo'lsa, «Qanday buyurtma beraman?» ni o'qing.",
        "Через этот бот можно заказать торты и сладости без звонков.\n\n"
        "<b>Что здесь можно сделать:</b>\n"
        "🍰 Посмотреть сладости с фото и ценами\n"
        "🎂 Выбрать размер торта\n"
        "🚗 Заказать доставку или забрать в филиале\n"
        "🔔 Получать сообщения о статусе заказа\n"
        "💬 Задать вопрос магазину\n\n"
        "Чтобы начать, нажмите «Открыть магазин». Если вы здесь впервые, прочитайте «Как сделать заказ?».")
    return text, InlineKeyboardMarkup(inline_keyboard=shop_button(lang) + [
        [button(tr(lang, "📖 Qanday buyurtma beraman?", "📖 Как сделать заказ?"), "m:how")],
        [button(tr(lang, "🚗 Yetkazish", "🚗 Доставка"), "m:place"), button(tr(lang, "📦 Buyurtmalarim", "📦 Мои заказы"), "m:orders")],
        [button(tr(lang, "👤 Ma'lumotlarim", "👤 Мои данные"), "m:me"), button(tr(lang, "💬 Savol berish", "💬 Задать вопрос"), "m:ask")],
        [button("🌐 Til / Язык", "m:lang")]])


def page_how(lang: str) -> str:
    pay = tr(lang, "naqd yoki karta bilan, olganda", "наличными или картой при получении")
    if PAY_TOKEN:
        pay += tr(lang, ", yoki hozir onlayn", ", или сразу онлайн")
    return tr(
        lang,
        "<b>📖 Qanday buyurtma beriladi</b>\n\n"
        "1. «Do'konni ochish» tugmasini bosing.\n"
        "2. Shirinlikni tanlang. Tort bo'lsa, necha kishilik ekanini belgilang.\n"
        "3. Savatni oching va «Buyurtma berish» ni bosing.\n"
        "4. Olib ketish yoki yetkazishni, kun va soatni tanlang.\n"
        "5. Ism va telefoningizni yozib, tasdiqlang.\n\n",
        "<b>📖 Как сделать заказ</b>\n\n"
        "1. Нажмите «Открыть магазин».\n"
        "2. Выберите сладости. Для торта укажите, на сколько человек.\n"
        "3. Откройте корзину и нажмите «Оформить заказ».\n"
        "4. Выберите самовывоз или доставку, день и время.\n"
        "5. Напишите имя и телефон и подтвердите.\n\n") + (
        f"💳 {tr(lang, "To'lov", "Оплата")}: {pay}.\n\n") + tr(
        lang,
        "<b>Keyin nima bo'ladi?</b>\nDo'kon buyurtmani ko'rib chiqadi. Qabul qilinganda, tayyor bo'lganda va "
        "yo'lga chiqqanda shu yerga xabar keladi.",
        "<b>Что дальше?</b>\nМагазин рассмотрит заказ. Когда его примут, приготовят и отправят, сюда придёт сообщение.")


def page_place(lang: str) -> str:
    s = shop()
    d = s["delivery"]
    lines = [tr(lang, "<b>🚗 Yetkazib berish</b>", "<b>🚗 Доставка</b>"),
             tr(lang, f"Hudud ichida bepul: {', '.join(z['name'] for z in d['zones'])}. Tashqarisida har km uchun "
                      f"{som(d['per_km'])}, {d['max_km']} km gacha.",
                f"Бесплатно в зонах: {', '.join(z.get('name_ru') or z['name'] for z in d['zones'])}. За их пределами "
                f"{som(d['per_km'], 'ru')} за км, до {d['max_km']} км.") if d.get("zones") else
             tr(lang, f"{d['free_km']} km gacha bepul, keyin har km uchun {som(d['per_km'])}. "
                      f"Eng yaqin filialdan {d['max_km']} km gacha yetkazamiz.",
                f"До {d['free_km']} км бесплатно, далее {som(d['per_km'], 'ru')} за км. "
                f"Доставляем до {d['max_km']} км от ближайшего филиала."), "",
             tr(lang, "<b>🏪 Olib ketish: filiallar</b>", "<b>🏪 Самовывоз: филиалы</b>")]
    for b in s["branches"]:
        lines += [f"\n<b>{escape(named(b, lang))}</b>", f"📍 {escape(named(b, lang, 'address'))}",
                  f"🕘 {b['open']}–{b['close']}", f"📞 {escape(b['phone'])}",
                  f'🗺 <a href="https://maps.google.com/?q={b["lat"]},{b["lng"]}">{tr(lang, "Xaritada ochish", "Открыть на карте")}</a>']
    return "\n".join(lines)


def page_orders(lang: str, uid: int) -> str:
    rows = query("SELECT * FROM orders WHERE user_id=? ORDER BY created DESC LIMIT 5", uid)
    if not rows:
        return tr(lang, "Hozircha buyurtma yo'q. Birinchisini berish uchun do'konni oching.",
                  "Заказов пока нет. Чтобы сделать первый, откройте магазин.")
    out = ""
    for r in rows:
        one = (f"<b>№{r['id']}</b> — {status_label(shown_status(r), lang)}\n"
               f"{order_text(json.loads(r['data']), lang) if r['data'] else r['body']}")
        if out and len(out) + len(one) > 3800:      # Telegram xabari 4096 belgidan oshmaydi
            break
        out += ("\n\n" if out else "") + one
    return out


def page_ask(lang: str) -> str:
    return tr(lang, "<b>💬 Savol berish</b>\n\nSavolingizni shu chatga oddiy xabar qilib yozing. Rasm ham yuborsangiz bo'ladi. "
                    "Do'kon javobi shu yerga keladi.",
              "<b>💬 Задать вопрос</b>\n\nНапишите вопрос обычным сообщением в этот чат. Можно отправить и фото. "
              "Ответ магазина придёт сюда.")


# ---------- tanishuv: telefonni tasdiqlash va joylashuv ----------
SKIP = ("O'tkazib yuborish", "Пропустить")


def user(uid: int) -> dict:
    row = query("SELECT phone, lat, lng FROM users WHERE id=?", uid)
    return dict(row[0]) if row else {"phone": None, "lat": None, "lng": None}


def page_me(lang: str, uid: int) -> tuple[str, InlineKeyboardMarkup]:
    u = user(uid)
    phone = f"✅ {escape(u['phone'])}" if u["phone"] else tr(lang, "tasdiqlanmagan", "не подтверждён")
    place = tr(lang, "✅ saqlangan", "✅ сохранено") if u["lat"] is not None else tr(lang, "yuborilmagan", "не отправлено")
    text = tr(lang, "<b>👤 Ma'lumotlarim</b>", "<b>👤 Мои данные</b>") + (
        f"\n\n📱 {tr(lang, 'Telefon', 'Телефон')}: {phone}\n📍 {tr(lang, 'Joylashuv', 'Местоположение')}: {place}\n\n") + tr(
        lang, "Telefon buyurtmani tasdiqlash uchun, joylashuv yetkazish narxini hisoblash uchun kerak.",
        "Телефон нужен для подтверждения заказа, местоположение для расчёта доставки.")
    rows = [[button(tr(lang, "📱 Raqamni yuborish", "📱 Отправить номер"), "m:phone"),
             button(tr(lang, "📍 Joylashuv", "📍 Местоположение"), "m:geo")]]
    if u["phone"] or u["lat"] is not None:
        rows.append([button(tr(lang, "🗑 Ma'lumotlarimni o'chirish", "🗑 Удалить мои данные"), "m:forget")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows + [[button(tr(lang, "‹ Bosh menyu", "‹ Главное меню"), "m:home")]])


async def ask_phone(bot: Bot, uid: int, lang: str) -> None:
    kb = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True, keyboard=[
        [KeyboardButton(text=tr(lang, "📱 Raqamni yuborish", "📱 Отправить номер"), request_contact=True)]])
    await bot.send_message(uid, tr(
        lang, "<b>Telefon raqamingizni tasdiqlang</b>\n\nPastdagi tugmani bosing, Telegram raqamingizni o'zi yuboradi. "
              "Buyurtma berish uchun bu bir marta kerak: do'kon siz bilan bog'lana oladi.",
        "<b>Подтвердите номер телефона</b>\n\nНажмите кнопку внизу, Telegram сам отправит ваш номер. "
        "Для заказа это нужно один раз: магазин сможет с вами связаться."), reply_markup=kb)


async def ask_place(bot: Bot, uid: int, lang: str) -> None:
    kb = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True, keyboard=[
        [KeyboardButton(text=tr(lang, "📍 Joylashuvni yuborish", "📍 Отправить местоположение"), request_location=True)],
        [KeyboardButton(text=tr(lang, *SKIP))]])
    await bot.send_message(uid, tr(
        lang, "<b>Joylashuvingizni yuboring</b>\n\nEng yaqin filial va yetkazish narxini ko'rsataman. Ixtiyoriy: o'tkazib yuborsangiz ham bo'ladi.",
        "<b>Отправьте местоположение</b>\n\nПокажу ближайший филиал и цену доставки. Необязательно: можно пропустить."), reply_markup=kb)


def lang_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[button(v, f"lang:{k}")] for k, v in LANG_NAMES.items()])


def with_back(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=shop_button(lang) + [[button(tr(lang, "‹ Bosh menyu", "‹ Главное меню"), "m:home")]])


@router.message(CommandStart())
async def start(m: Message) -> None:
    if not query("SELECT 1 FROM users WHERE id=? AND lang IS NOT NULL", m.from_user.id):
        save_lang(m.from_user.id, "ru" if (m.from_user.language_code or "").startswith("ru") else "uz")
    if m.chat.type != "private":      # guruhda do'kon tugmasi ishlamaydi
        await m.answer("Bot ishlayapti. Guruh raqamini bilish uchun /id yozing.")
        return
    lang = lang_of(m.from_user.id)
    text, kb = page_home(lang, m.from_user.first_name)
    await m.answer(text, reply_markup=kb)
    if not user(m.from_user.id)["phone"]:
        await ask_phone(m.bot, m.from_user.id, lang)


@router.message(Command("yordam", "help"), F.chat.type == "private")
async def how(m: Message) -> None:
    lang = lang_of(m.from_user.id)
    await m.answer(page_how(lang), reply_markup=with_back(lang))


@router.message(Command("til"), F.chat.type == "private")
async def choose_lang(m: Message) -> None:
    await m.answer("Tilni tanlang / Выберите язык", reply_markup=lang_keyboard())


@router.callback_query(F.data.startswith("m:") | F.data.startswith("lang:"))
async def menu(c: CallbackQuery) -> None:
    """Bosh menyu tugmalari: o'sha xabarning o'zi yangilanadi."""
    kind, key = c.data.split(":", 1)
    if kind == "lang":
        save_lang(c.from_user.id, key)
        key = "home"
    lang = lang_of(c.from_user.id)
    if key in ("phone", "geo"):
        await c.answer()
        await (ask_phone if key == "phone" else ask_place)(c.bot, c.from_user.id, lang)
        return
    if key == "forget":
        query("UPDATE users SET phone=NULL, lat=NULL, lng=NULL WHERE id=?", c.from_user.id)
    if key == "home":
        text, kb = page_home(lang, c.from_user.first_name)
    elif key in ("me", "forget"):
        text, kb = page_me(lang, c.from_user.id)
    elif key == "lang":
        text, kb = "Tilni tanlang / Выберите язык", lang_keyboard()
    else:
        pages = {"how": page_how, "place": page_place, "ask": page_ask}
        text = page_orders(lang, c.from_user.id) if key == "orders" else pages.get(key, page_how)(lang)
        kb = with_back(lang)
    await c.answer(tr(lang, "O'chirildi", "Удалено") if key == "forget" else None)
    if not isinstance(c.message, Message):      # juda eski xabarni tahrirlab bo'lmaydi
        await c.bot.send_message(c.from_user.id, text, reply_markup=kb, disable_web_page_preview=True)
        return
    try:
        await c.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    except TelegramBadRequest as e:
        if "not modified" not in str(e):
            await c.bot.send_message(c.from_user.id, text, reply_markup=kb, disable_web_page_preview=True)


async def introduce(bot: Bot) -> None:
    """Bot tavsifi va buyruqlar ro'yxatini Telegramga yozadi. O'tmasa ham bot ishlayveradi."""
    try:
        for code, i in ((None, 0), ("ru", 1)):
            key = ("uz", "ru")[i]
            commands = [BotCommand(command=k, description=v[i]) for k, v in COMMANDS.items()]
            await bot.set_my_commands(commands, language_code=code)
            await bot.set_my_description(ABOUT[key], language_code=code)
            await bot.set_my_short_description(SHORT[key], language_code=code)
        log.info("bot tavsifi va buyruqlari yangilandi")
        if ADMIN:
            commands = [BotCommand(command="admin", description="Do'konni boshqarish"),
                        BotCommand(command="bugun", description="Bugun topshiriladigan buyurtmalar"),
                        BotCommand(command="id", description="Chat raqami")]
            if not ADMIN.startswith("-"):
                commands = [BotCommand(command=k, description=v[0]) for k, v in COMMANDS.items()] + commands
            await bot.set_my_commands(commands, scope=BotCommandScopeChat(chat_id=int(ADMIN)))
    except Exception:
        log.exception("bot tavsifi yangilanmadi")


@router.message(Command("id"))
async def chat_id(m: Message) -> None:
    await m.answer(f"Shu chat raqami: <code>{m.chat.id}</code>")


def shown_status(r: sqlite3.Row) -> str:
    """'wait' — onlayn to'lov kutilmoqda, 'exp' — vaqtida to'lanmagan."""
    if r["status"] == "wait" and now() - datetime.fromisoformat(r["created"]) > timedelta(minutes=PAY_MINUTES):
        return "exp"
    return r["status"]


def status_label(status: str, lang: str) -> str:
    if status in STATUS:
        return tr(lang, *STATUS[status][:2])
    return {"wait": tr(lang, "💳 To'lov kutilmoqda", "💳 Ожидает оплаты"),
            "exp": tr(lang, "❌ To'lanmagan, bekor bo'ldi", "❌ Не оплачен, отменён")}.get(
        status, tr(lang, "🕓 Tasdiq kutilmoqda", "🕓 Ожидает подтверждения"))


@router.message(Command("buyurtmalar"))
async def my_orders(m: Message) -> None:
    lang = lang_of(m.from_user.id)
    await m.answer(page_orders(lang, m.from_user.id), reply_markup=with_back(lang) if m.chat.type == "private" else None)


@router.message(Command("bugun"))
async def today_orders(m: Message) -> None:
    """Do'kon egasi uchun: bugun topshiriladigan buyurtmalar."""
    if str(m.chat.id) != ADMIN:
        return
    rows = query("SELECT * FROM orders WHERE day=? AND status NOT IN ('no','wait') ORDER BY created", now().date().isoformat())
    head = f"Bugun topshiriladi: {len(rows)} ta, {som(sum(r['total'] for r in rows))}"
    await m.answer(head)
    for r in rows:
        await m.answer(f"<b>№{r['id']}</b>\n{r['body']}")


@router.message(F.contact, F.chat.type == "private")
async def contact(m: Message) -> None:
    """Mijoz raqamini botda yoki mini appda ulashganda keladi. Faqat o'z raqami qabul qilinadi."""
    uid, lang = m.from_user.id, lang_of(m.from_user.id)
    if m.contact.user_id != uid:
        await m.answer(tr(lang, "Bu sizning raqamingiz emas. «Raqamni yuborish» tugmasini bosing.",
                          "Это не ваш номер. Нажмите кнопку «Отправить номер»."))
        return
    old = user(uid)
    phone = "+" + digits(m.contact.phone_number)
    query("INSERT INTO users(id, phone) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET phone=excluded.phone", uid, phone)
    await m.answer(tr(lang, "✅ Raqamingiz tasdiqlandi", "✅ Номер подтверждён") + f": {escape(phone)}", reply_markup=ReplyKeyboardRemove())
    if not old["phone"] and old["lat"] is None:
        await ask_place(m.bot, uid, lang)


@router.message(F.location, F.chat.type == "private")
async def place(m: Message) -> None:
    uid, lang, s = m.from_user.id, lang_of(m.from_user.id), shop()
    lat, lng = round(m.location.latitude, 6), round(m.location.longitude, 6)
    query("INSERT INTO users(id, lat, lng) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET lat=excluded.lat, lng=excluded.lng", uid, lat, lng)
    b = min(s["branches"], key=lambda b: distance_km(b["lat"], b["lng"], lat, lng))
    text = tr(lang, "✅ Joylashuv saqlandi.", "✅ Местоположение сохранено.") + (
        f"\n\n🏪 {tr(lang, 'Eng yaqin filial', 'Ближайший филиал')}: <b>{escape(named(b, lang))}</b>"
        f" ({distance_km(b['lat'], b['lng'], lat, lng):.1f} {tr(lang, 'km', 'км')})\n🚗 ")
    price = delivery_price(s, lat, lng)
    if price is None:
        text += tr(lang, f"Bu joyga yetkazmaymiz: {s['delivery']['max_km']} km dan uzoq. Filialdan olib ketishingiz mumkin.",
                   f"Сюда не доставляем: дальше {s['delivery']['max_km']} км. Можно забрать в филиале.")
    else:
        text += tr(lang, "Yetkazish", "Доставка") + ": <b>" + (som(price[0], lang) if price[0] else tr(lang, "bepul", "бесплатно")) + "</b>"
    await m.answer(text, reply_markup=ReplyKeyboardRemove())
    await m.answer(tr(lang, "Endi buyurtma berishingiz mumkin 👇", "Теперь можно сделать заказ 👇"), reply_markup=with_back(lang))


@router.message(F.text.in_({tr(x, *SKIP) for x in LANGS}), F.chat.type == "private")
async def skip(m: Message) -> None:
    lang = lang_of(m.from_user.id)
    await m.answer(tr(lang, "Mayli, joylashuvni keyin ham yuborsangiz bo'ladi.", "Хорошо, местоположение можно отправить позже."),
                   reply_markup=ReplyKeyboardRemove())
    await m.answer(tr(lang, "Endi buyurtma berishingiz mumkin 👇", "Теперь можно сделать заказ 👇"), reply_markup=with_back(lang))


async def change_status(bot: Bot, oid: str, uid: int, key: str) -> str:
    """Holatni yozadi, mijozga aytadi, do'kon chatidagi xabarni yangilaydi. Natijani matn qilib qaytaradi."""
    row = query("SELECT * FROM orders WHERE id=?", oid)
    r = row[0] if row else None
    if r and r["status"] == key:
        return "Allaqachon shu holatda."
    query("UPDATE orders SET status=? WHERE id=?", key, oid)
    lang = lang_of(uid)
    note = tr(lang, *STATUS[key][2:])
    if key == "no" and r and r["paid"]:
        note += tr(lang, " To'langan pulni qaytarish bo'yicha ham u bilan gaplashasiz.", " Возврат оплаты обсудите с ним же.")
    try:
        await bot.send_message(uid, f"<b>№{oid}</b> — {tr(lang, *STATUS[key][:2])}\n{note}")
        told = "Mijozga xabar yuborildi."
    except Exception:
        log.exception("mijozga xabar bormadi")
        told = "Holat o'zgardi, lekin mijozga xabar bormadi. Telefon qiling."
    if r and r["msg"] and r["data"] and ADMIN:
        try:
            await bot.edit_message_text(shop_text(oid, uid, json.loads(r["data"]), bool(r["paid"]), key), chat_id=int(ADMIN),
                                        message_id=r["msg"], reply_markup=status_keyboard(oid, uid), disable_web_page_preview=True)
        except Exception:
            log.warning("do'kon xabari yangilanmadi: %s", oid)
    return told


@router.callback_query(F.data.startswith("st:"))
async def set_status(c: CallbackQuery, bot: Bot) -> None:
    import admin
    if not isinstance(c.message, Message) or str(c.message.chat.id) != ADMIN and not await admin.is_admin(bot, c.from_user.id):
        await c.answer("Bu tugma faqat do'kon uchun.", show_alert=True)
        return
    _, key, oid, uid = c.data.split(":")
    row = query("SELECT msg FROM orders WHERE id=?", oid)
    told = await change_status(bot, oid, int(uid), key)
    if not (row and row[0]["msg"] == c.message.message_id and str(c.message.chat.id) == ADMIN):   # paneldan ochilgan nusxa yoki eski xabar
        base = c.message.html_text.split("\n\nHolat:")[0]
        try:
            await c.message.edit_text(f"{base}\n\nHolat: {STATUS[key][0]}", reply_markup=c.message.reply_markup, disable_web_page_preview=True)
        except Exception:
            log.warning("xabar yangilanmadi: %s", oid)
    await c.answer(told)


# ---------- onlayn to'lov (Telegram Payments: Click yoki Payme) ----------
@router.pre_checkout_query()
async def before_pay(q: PreCheckoutQuery) -> None:
    row = query("SELECT * FROM orders WHERE id=? AND user_id=?", q.invoice_payload, q.from_user.id)
    ok = bool(row) and shown_status(row[0]) == "wait" and q.total_amount == row[0]["total"] * 100
    await q.answer(ok=ok, error_message=None if ok else tr(
        lang_of(q.from_user.id), "Bu buyurtmaning to'lov vaqti o'tgan. Qaytadan buyurtma bering.",
        "Время оплаты этого заказа истекло. Оформите заказ заново."))


@router.message(F.successful_payment)
async def paid(m: Message, bot: Bot) -> None:
    oid = m.successful_payment.invoice_payload
    row = query("SELECT * FROM orders WHERE id=?", oid)
    if not row:      # server shu orada bazasiz qayta ishga tushgan
        await bot.send_message(int(ADMIN), f"⚠️ №{escape(oid)} uchun {som(m.successful_payment.total_amount // 100)} to'landi, "
                               f'lekin tarkibi saqlanmagan. <a href="tg://user?id={m.from_user.id}">Mijozga yozing</a>.')
        return
    r = row[0]
    if r["paid"]:
        return
    query("UPDATE orders SET status='new', paid=1, photo=NULL WHERE id=?", oid)
    o = json.loads(r["data"])
    await tell_customer(bot, oid, r["user_id"], o, paid=True)
    for wait in (0, 3, 10):
        await asyncio.sleep(wait)
        try:
            msg = await send_to_shop(bot, oid, r["user_id"], o, r["photo"], paid=True)
            query("UPDATE orders SET msg=? WHERE id=?", msg, oid)
            return
        except Exception:
            log.exception("to'langan buyurtma do'konga bormadi: %s", oid)


# ---------- savol-javob: mijoz botga yozadi, do'kon javob beradi ----------
@router.message(F.chat.func(lambda c: str(c.id) == ADMIN), F.reply_to_message)
async def shop_reply(m: Message, bot: Bot) -> None:
    src = m.reply_to_message
    found = re.search(r"#u(\d+)", src.text or "") if src.from_user and src.from_user.id == bot.id else None
    if not found:
        return
    try:
        await m.copy_to(int(found[1]))
        await m.reply("Mijozga yuborildi.")
    except Exception:
        log.exception("javob bormadi")
        await m.reply("Yuborilmadi: mijoz botni to'xtatgan bo'lishi mumkin.")


@router.message(F.chat.type == "private", ~F.text.startswith("/"))
async def question(m: Message, bot: Bot) -> None:
    if str(m.chat.id) == ADMIN:
        return
    lang = lang_of(m.from_user.id)
    if not ADMIN:
        await m.answer(tr(lang, "Do'kon hali savollarni qabul qilishga ulanmagan.", "Магазин ещё не подключён к приёму вопросов."))
        return
    if too_fast(m.from_user.id, last_questions, 5):
        await m.answer(tr(lang, "Biroz kutib, keyin yozing.", "Подождите немного и напишите снова."))
        return
    try:
        head = await bot.send_message(int(ADMIN), f"❓ <b>{escape(m.from_user.full_name)}</b> savol berdi  #u{m.from_user.id}\n"
                                      "Javob berish uchun shu xabarga «Javob berish» (Reply) qiling.")
        await m.copy_to(int(ADMIN), reply_to_message_id=head.message_id)
        await m.answer(tr(lang, "Savolingiz do'konga yuborildi. Javob shu yerga keladi.",
                          "Ваш вопрос отправлен в магазин. Ответ придёт сюда."))
    except Exception:
        log.exception("savol do'konga bormadi")
        await m.answer(tr(lang, "Savol yuborilmadi. Birozdan keyin yozing.", "Вопрос не отправился. Напишите чуть позже."))


@router.message(F.chat.type == "private", F.text.startswith("/"))
async def unknown_command(m: Message) -> None:
    lang = lang_of(m.from_user.id)
    text, kb = page_home(lang)
    await m.answer(tr(lang, "Bunday buyruq yo'q. Mana bosh menyu:", "Такой команды нет. Вот главное меню:") + "\n\n" + text, reply_markup=kb)


# ---------- sayt (mini app) ----------
last_orders: dict[int, list[float]] = {}
last_questions: dict[int, list[float]] = {}


def too_fast(uid: int, seen: dict[int, list[float]], limit: int) -> bool:
    """Bir daqiqada limitdan ko'p bo'lsa True."""
    recent = [t for t in seen.get(uid, []) if time.monotonic() - t < 60]
    if len(recent) < limit:
        seen[uid] = recent + [time.monotonic()]
    return len(recent) >= limit


last_no = 0


def new_id() -> str:
    """O'sib boradigan oddiy raqam. Daqiqadan olinadi, shuning uchun baza o'chsa ham takrorlanmaydi."""
    global last_no
    n = max(1000 + int((now() - datetime(2026, 12, 24, tzinfo=TASHKENT)).total_seconds() // 60), last_no + 1)
    while query("SELECT 1 FROM orders WHERE id=?", str(n)):
        n += 1
    last_no = n
    return str(n)


def check_user(init_data) -> int:
    """So'rov haqiqatan Telegramdan kelganini imzo orqali tekshiradi."""
    try:
        d = safe_parse_webapp_init_data(TOKEN, str(init_data or ""))
    except ValueError:
        raise web.HTTPUnauthorized() from None
    if d.user is None or datetime.now(timezone.utc) - d.auth_date > timedelta(hours=24):
        raise web.HTTPUnauthorized()
    return d.user.id


async def read_json(req: web.Request) -> dict:
    try:
        d = await req.json()
    except ValueError:
        d = None
    if not isinstance(d, dict):
        raise web.HTTPBadRequest()
    return d


async def index(_: web.Request) -> web.FileResponse:
    return web.FileResponse(BASE / "web" / "index.html", headers={"Cache-Control": "no-cache"})


async def api_shop(_: web.Request) -> web.Response:
    return web.json_response(shop() | {"online": bool(PAY_TOKEN), "pay_minutes": PAY_MINUTES,
                                       "today": now().date().isoformat()}, headers={"Cache-Control": "no-cache"})


async def api_me(req: web.Request) -> web.Response:
    import admin
    data = await read_json(req)
    uid = check_user(data.get("initData"))
    save_lang(uid, data.get("setLang"))
    row = query("SELECT lang FROM users WHERE id=?", uid)
    u = user(uid)
    return web.json_response({"phone": u["phone"] or "", "lat": u["lat"], "lng": u["lng"], "lang": row[0]["lang"] if row else None,
                              "admin": await admin.is_admin(req.app["bot"], uid)})


async def api_orders(req: web.Request) -> web.Response:
    uid = check_user((await read_json(req)).get("initData"))
    rows = query("SELECT * FROM orders WHERE user_id=? AND data IS NOT NULL ORDER BY created DESC LIMIT 20", uid)
    return web.json_response([{"id": r["id"], "status": shown_status(r), "paid": bool(r["paid"]), **json.loads(r["data"])}
                              for r in rows])


async def api_order(req: web.Request) -> web.Response:
    data = await read_json(req)
    lang = data.get("lang") if data.get("lang") in LANGS else "uz"

    def bad(status: int, uz: str, ru: str) -> web.Response:
        return web.json_response({"error": tr(lang, uz, ru)}, status=status)

    try:
        uid = check_user(data.get("initData"))
    except web.HTTPUnauthorized:
        return bad(401, "Oynani yopib, botdan qaytadan oching.", "Закройте окно и откройте магазин из бота снова.")
    save_lang(uid, lang)
    try:
        o, photo = build_order(data), read_photo(data.get("photo"))
    except BadOrder as e:
        return bad(400, *e.args)
    if not ADMIN:
        return bad(503, "Do'kon hali buyurtma qabul qilishga ulanmagan.", "Магазин ещё не подключён к приёму заказов.")
    if shop().get("paused"):
        return bad(503, "Do'kon hozir yangi buyurtma olmayapti. Birozdan keyin urinib ko'ring.", "Магазин сейчас не принимает новые заказы. Попробуйте позже.")
    if not user(uid)["phone"]:
        return bad(403, "Avval raqamingizni tasdiqlang: telefon ostidagi «Raqamni Telegramdan olish» tugmasini bosing yoki botga /start yozing.",
                   "Сначала подтвердите номер: нажмите «Взять номер из Telegram» под полем телефона или напишите боту /start.")
    if too_fast(uid, last_orders, 3):
        return bad(429, "Juda tez-tez yuboryapsiz. Bir daqiqadan keyin urinib ko'ring.", "Слишком часто. Попробуйте через минуту.")

    oid = new_id()
    bot: Bot = req.app["bot"]
    failed = (502, "Buyurtma yuborilmadi. Birozdan keyin qayta urinib ko'ring.", "Заказ не отправился. Попробуйте чуть позже.")
    online = o["pay"] == "online"

    def save() -> None:
        query("INSERT INTO orders(id,user_id,created,day,total,status,body,data,pay,photo) VALUES(?,?,?,?,?,?,?,?,?,?)",
              oid, uid, now().isoformat(), o["day"], o["total"], "wait" if online else "new", order_text(o, for_shop=True),
              json.dumps(o, ensure_ascii=False), o["pay"], photo if online else None)

    if online:
        # do'konga faqat to'lov o'tgach boradi: qarang, paid()
        try:
            link = await bot.create_invoice_link(
                title=tr(lang, "Buyurtma", "Заказ") + f" №{oid}",
                description=", ".join(f"{named(i, lang)} × {i['q']}" for i in o["items"])[:250],
                payload=oid, provider_token=PAY_TOKEN, currency="UZS",
                prices=[LabeledPrice(label=tr(lang, "Jami", "Итого"), amount=o["total"] * 100)])
        except Exception:
            log.exception("to'lov havolasi ochilmadi")
            return bad(*failed)
        save()
        return web.json_response({"id": oid, "total": o["total"], "invoice": link})
    try:
        msg = await send_to_shop(bot, oid, uid, o, photo)
    except Exception:
        log.exception("buyurtma do'konga bormadi")
        return bad(*failed)
    save()
    query("UPDATE orders SET msg=? WHERE id=?", msg, oid)
    await tell_customer(bot, oid, uid, o)
    return web.json_response({"id": oid, "total": o["total"]})


# ---------- uyg'otib turish: bepul Render 15 daqiqa so'rovsiz qolsa uxlaydi ----------
async def health(_: web.Request) -> web.Response:
    return web.Response(text="ok")


async def ping_self(url: str, every: float = PING_MINUTES * 60) -> None:
    async with ClientSession(timeout=ClientTimeout(total=30)) as http:
        while True:
            await asyncio.sleep(every)
            try:
                async with http.get(url) as r:
                    if r.status != 200:
                        log.warning("uyg'otish so'rovi: HTTP %s", r.status)
            except Exception as e:
                log.warning("uyg'otish so'rovi o'tmadi: %r", e)


async def keep_awake(app: web.Application):
    """Faqat Render'da yoqiladi. PING_MINUTES=0 o'chiradi."""
    host = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
    task = asyncio.create_task(ping_self(host + "/health")) if host and PING_MINUTES > 0 else None
    if task:
        log.info("uyg'otib turish yoqildi: har %g daqiqada", PING_MINUTES)
    yield
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def on_start(app: web.Application) -> None:
    import admin
    bot: Bot = app["bot"]
    if URL.startswith("https://"):
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Do'kon", web_app=WebAppInfo(url=URL + "/")))
    await admin.restore(bot)
    log.info("do'kon chati (ADMIN_CHAT_ID): %s", "ulangan" if ADMIN else "ULANMAGAN, buyurtma qabul qilinmaydi")
    await introduce(bot)
    if MODE == "webhook" and URL.startswith("https://"):
        await bot.set_webhook(URL + "/webhook", secret_token=app["secret"],
                              allowed_updates=app["dp"].resolve_used_update_types())
        log.info("webhook ulandi: %s", URL)
    else:
        await bot.delete_webhook()
        app["poll"] = asyncio.create_task(app["dp"].start_polling(bot, handle_signals=False))
        log.info("polling rejimi")


async def on_stop(app: web.Application) -> None:
    if "poll" in app:
        await app["dp"].stop_polling()


def make_app(bot: Bot, dp: Dispatcher) -> web.Application:
    import admin
    app = web.Application(client_max_size=3 * 1024 * 1024)
    app["bot"], app["dp"] = bot, dp
    app["secret"] = sha256(("webhook" + TOKEN).encode()).hexdigest()
    app.router.add_get("/", index)
    app.router.add_get("/health", health)
    app.router.add_get("/api/shop", api_shop)
    app.router.add_post("/api/me", api_me)
    app.router.add_post("/api/orders", api_orders)
    app.router.add_post("/api/order", api_order)
    app.router.add_post("/api/admin/{act}", admin.api)
    app.router.add_get("/admin", admin.page)
    app.router.add_get("/photo/{id}.jpg", admin.photo)
    app.router.add_static("/img", BASE / "web" / "img")
    app.router.add_static("/lib", BASE / "web" / "lib")
    SimpleRequestHandler(dp, bot, secret_token=app["secret"]).register(app, path="/webhook")
    app.on_startup.append(on_start)
    app.cleanup_ctx.append(keep_awake)
    app.cleanup_ctx.append(admin.helper)
    app.on_shutdown.append(on_stop)
    setup_application(app, dp, bot=bot)
    return app


def make_preview() -> web.Application:
    """Token hali yozilmagan: do'kon ko'rinadi, lekin bot va buyurtma ishlamaydi."""
    import admin

    async def off(_: web.Request) -> web.Response:
        return web.json_response({"error": "Bot hali ulanmagan."}, status=503)

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/health", health)
    app.router.add_get("/api/shop", api_shop)
    app.router.add_post("/api/me", off)
    app.router.add_post("/api/orders", off)
    app.router.add_post("/api/order", off)
    app.router.add_post("/api/admin/{act}", off)
    app.router.add_get("/admin", admin.page)
    app.router.add_get("/photo/{id}.jpg", admin.photo)
    app.router.add_static("/img", BASE / "web" / "img")
    app.router.add_static("/lib", BASE / "web" / "lib")
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not TOKEN:
        log.warning("BOT_TOKEN yo'q: faqat do'kon ko'rinadi. Tokenni yozib, qayta ishga tushiring.")
        web.run_app(make_preview(), host="0.0.0.0", port=PORT)
        return
    import admin
    dp = Dispatcher()
    dp.include_router(admin.router)     # avval egasining buyruqlari, keyin mijozniki
    dp.include_router(router)
    web.run_app(make_app(Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML")), dp), host="0.0.0.0", port=PORT)


if __name__ == "__main__":
    main()
