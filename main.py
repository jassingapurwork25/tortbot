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
import random
import re
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from html import escape
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandStart
from aiogram.types import (BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           LabeledPrice, MenuButtonWebApp, Message, PreCheckoutQuery, WebAppInfo)
from aiogram.utils.web_app import safe_parse_webapp_init_data
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import ClientSession, ClientTimeout, web
from dotenv import load_dotenv

BASE = Path(__file__).parent
load_dotenv(BASE / ".env")

TOKEN = os.getenv("BOT_TOKEN", "").strip()
# Render manzilni RENDER_EXTERNAL_URL orqali o'zi beradi
URL = (os.getenv("WEBAPP_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
ADMIN = os.getenv("ADMIN_CHAT_ID", "").strip().strip("0") and os.getenv("ADMIN_CHAT_ID", "").strip()  # 0 = hali ulanmagan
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
        if w in ("Click", "Payme", "VIP"):
            return w
        out = w
        for a, b in (("yo'", "йў"), ("o'", "ў"), ("g'", "ғ"), ("sh", "ш"), ("ch", "ч"),
                     ("yo", "ё"), ("yu", "ю"), ("ya", "я"), ("ye", "е")):
            out = re.sub(a, lambda x, b=b: b.capitalize() if x[0][0].isupper() else b, out, flags=re.I)
        out = re.sub(r"^e", "э", re.sub(r"^E", "Э", out)).replace("'", "ъ")
        return "".join(_CYR.get(c) or (_CYR[c.lower()].upper() if c.lower() in _CYR else c) for c in out)
    return re.sub(r"[A-Za-z][A-Za-z']*", word, re.sub(r"[‘’`ʻʼ]", "'", text))


def tr(lang: str, uz: str, ru: str) -> str:
    return ru if lang == "ru" else cyr(uz) if lang == "cyr" else uz


def named(x: dict, lang: str, key: str = "name") -> str:
    return tr(lang, x[key], x.get(key + "_ru") or x[key])


# ---------- ma'lumotlar ----------
def shop() -> dict:
    """products.json har safar qayta o'qiladi: narxni o'zgartirsangiz, darhol ko'rinadi."""
    return json.loads((BASE / "products.json").read_text(encoding="utf-8"))


def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, user_id INTEGER, "
                "created TEXT, day TEXT, total INTEGER, status TEXT, body TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, phone TEXT)")
    # eski bazaga yangi ustunlar
    for table, cols in (("orders", ("data TEXT", "pay TEXT", "paid INTEGER DEFAULT 0", "photo BLOB")), ("users", ("lang TEXT",))):
        have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        for c in cols:
            if c.split()[0] not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {c}")
    return con


def query(sql: str, *args) -> list[sqlite3.Row]:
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


def delivery_price(s: dict, lat: float, lng: float) -> tuple[int, float] | None:
    """(narx, km) eng yaqin filialdan. Juda uzoq bo'lsa None."""
    d = s["delivery"]
    km = math.floor(min(distance_km(b["lat"], b["lng"], lat, lng) for b in s["branches"]) * 10 + 0.5) / 10
    if km > d["max_km"]:
        return None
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

    name, phone, phone2 = text("name", 60), text("phone", 25), text("phone2", 25)
    if not name:
        raise BadOrder("Ismingizni yozing.", "Напишите ваше имя.")
    if not 9 <= len(digits(phone)) <= 15:
        raise BadOrder("Telefon raqamingizni to'liq yozing.", "Напишите номер телефона полностью.")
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
    hour = text("time", 5)
    if hour not in s["hours"]:
        raise BadOrder("Soatni tanlang.", "Выберите время.")
    o = dict(items=items, name=name, phone=phone, phone2=phone2, day=day.isoformat(), hour=hour, note=text("note", 300))
    if delivery:
        o["address"] = text("address", 200)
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
              f"📅 {day:%d.%m.%Y}, {o['hour']}", f"👤 {escape(o['name'])}",
              f"📞 {escape(o['phone'])}" + (f", {escape(o['phone2'])}" if o["phone2"] else ""), place]
    if o["note"]:
        lines.append(f"💬 {escape(o['note'])}")
    return "\n".join(lines)


def status_keyboard(oid: str, uid: int) -> InlineKeyboardMarkup:
    b = [InlineKeyboardButton(text=v[0], callback_data=f"st:{k}:{oid}:{uid}") for k, v in STATUS.items()]
    return InlineKeyboardMarkup(inline_keyboard=[b[:2], b[2:4], b[4:]])


async def send_to_shop(bot: Bot, oid: str, uid: int, o: dict, photo: bytes | None, paid: bool = False) -> None:
    """Buyurtmani do'kon chatiga yuboradi. Xabar bormasa, xato ko'taradi."""
    head = f"🆕 <b>Yangi buyurtma №{oid}</b>" + ("\n✅ <b>Onlayn to'langan</b>" if paid else "")
    msg = await bot.send_message(int(ADMIN), f"{head}\n\n{order_text(o, for_shop=True)}\n\n"
                                 f'<a href="tg://user?id={uid}">Mijozga yozish</a>',
                                 reply_markup=status_keyboard(oid, uid), disable_web_page_preview=True)
    if photo:
        try:
            await bot.send_photo(int(ADMIN), BufferedInputFile(photo, "namuna.jpg"),
                                 caption=f"№{oid}: mijoz yuborgan namuna", reply_to_message_id=msg.message_id)
        except Exception:
            log.exception("namuna rasm bormadi")
            await bot.send_message(int(ADMIN), f"№{oid}: mijoz namuna rasm qo'shgan, lekin u yuborilmadi. Mijozdan so'rang.")


async def tell_customer(bot: Bot, oid: str, uid: int, o: dict, paid: bool = False) -> None:
    lang = lang_of(uid)
    head = tr(lang, "Buyurtmangiz do'konga yuborildi.", "Ваш заказ отправлен в магазин.")
    if paid:
        head = tr(lang, "To'lov o'tdi. ", "Оплата прошла. ") + head
    tail = tr(lang, "Do'kon tasdiqlashi bilan shu yerga xabar keladi.", "Как только магазин подтвердит заказ, сюда придёт сообщение.")
    try:
        await bot.send_message(uid, f"{head} <b>№{oid}</b>\n\n{order_text(o, lang)}\n\n{tail}")
    except Exception:
        log.warning("mijozga tasdiq bormadi: %s", uid)


# ---------- bot ----------
@router.message(CommandStart())
async def start(m: Message) -> None:
    if not query("SELECT 1 FROM users WHERE id=? AND lang IS NOT NULL", m.from_user.id):
        save_lang(m.from_user.id, "ru" if (m.from_user.language_code or "").startswith("ru") else "uz")
    lang, kb = lang_of(m.from_user.id), None
    if URL.startswith("https://") and m.chat.type == "private":
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text=tr(lang, "🍰 Do'konni ochish", "🍰 Открыть магазин"), web_app=WebAppInfo(url=URL + "/"))]])
    hello = tr(lang, "Assalomu alaykum", "Здравствуйте")
    await m.answer(f"{hello}, {escape(m.from_user.first_name)}!\n\n" + tr(
        lang, "Kekslar, tortlar va shirinliklarni shu yerning o'zida tanlab, buyurtma bering. "
              "Savolingiz bo'lsa, shu botga yozing: do'kon javob beradi.",
        "Выбирайте кексы, торты и сладости и заказывайте прямо здесь. "
        "Есть вопрос? Напишите в этот бот: магазин ответит.")
        + "\n\n/buyurtmalar — " + tr(lang, "buyurtmalaringiz", "ваши заказы"), reply_markup=kb)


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
    rows = query("SELECT * FROM orders WHERE user_id=? ORDER BY created DESC LIMIT 5", m.from_user.id)
    if not rows:
        await m.answer(tr(lang, "Hozircha buyurtma yo'q.", "Заказов пока нет."))
        return
    await m.answer("\n\n".join(
        f"<b>№{r['id']}</b> — {status_label(shown_status(r), lang)}\n"
        f"{order_text(json.loads(r['data']), lang) if r['data'] else r['body']}" for r in rows))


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


@router.message(F.contact)
async def contact(m: Message) -> None:
    """Mijoz mini appda raqamini ulashganda keladi."""
    if m.contact.user_id != m.from_user.id:
        return
    phone = "+" + m.contact.phone_number.lstrip("+")
    query("INSERT INTO users(id, phone) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET phone=excluded.phone",
          m.from_user.id, phone)


@router.callback_query(F.data.startswith("st:"))
async def set_status(c: CallbackQuery, bot: Bot) -> None:
    if not c.message or str(c.message.chat.id) != ADMIN:
        await c.answer("Bu tugma faqat do'kon uchun.", show_alert=True)
        return
    _, key, oid, uid = c.data.split(":")
    row = query("SELECT status FROM orders WHERE id=?", oid)
    if row and row[0]["status"] == key:
        await c.answer("Allaqachon shu holatda.")
        return
    query("UPDATE orders SET status=? WHERE id=?", key, oid)
    lang, label = lang_of(int(uid)), STATUS[key][0]
    note = tr(lang, *STATUS[key][2:])
    if key == "no" and query("SELECT 1 FROM orders WHERE id=? AND paid=1", oid):
        note += tr(lang, " To'langan pulni qaytarish bo'yicha ham u bilan gaplashasiz.", " Возврат оплаты обсудите с ним же.")
    try:
        await bot.send_message(int(uid), f"<b>№{oid}</b> — {tr(lang, *STATUS[key][:2])}\n{note}")
        told = "Mijozga xabar yuborildi."
    except Exception:
        log.exception("mijozga xabar bormadi")
        told = "Holat o'zgardi, lekin mijozga xabar bormadi. Telefon qiling."
    base = c.message.html_text.split("\n\nHolat:")[0]
    try:
        await c.message.edit_text(f"{base}\n\nHolat: {label}", reply_markup=c.message.reply_markup)
    except Exception:
        log.exception("xabar yangilanmadi")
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
            await send_to_shop(bot, oid, r["user_id"], o, r["photo"], paid=True)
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
    if not ADMIN or str(m.chat.id) == ADMIN:
        return
    lang = lang_of(m.from_user.id)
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


# ---------- sayt (mini app) ----------
last_orders: dict[int, list[float]] = {}
last_questions: dict[int, list[float]] = {}


def too_fast(uid: int, seen: dict[int, list[float]], limit: int) -> bool:
    """Bir daqiqada limitdan ko'p bo'lsa True."""
    recent = [t for t in seen.get(uid, []) if time.monotonic() - t < 60]
    if len(recent) < limit:
        seen[uid] = recent + [time.monotonic()]
    return len(recent) >= limit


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
    data = await read_json(req)
    uid = check_user(data.get("initData"))
    save_lang(uid, data.get("setLang"))
    row = query("SELECT phone, lang FROM users WHERE id=?", uid)
    return web.json_response({"phone": row[0]["phone"] or "" if row else "", "lang": row[0]["lang"] if row else None})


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
    if too_fast(uid, last_orders, 3):
        return bad(429, "Juda tez-tez yuboryapsiz. Bir daqiqadan keyin urinib ko'ring.", "Слишком часто. Попробуйте через минуту.")

    oid = f"{now():%d%m}-{''.join(random.choices('ABCDEFGHJKLMNPQRSTUVWXYZ23456789', k=4))}"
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
        await send_to_shop(bot, oid, uid, o, photo)
    except Exception:
        log.exception("buyurtma do'konga bormadi")
        return bad(*failed)
    save()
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
    bot: Bot = app["bot"]
    if URL.startswith("https://"):
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Do'kon", web_app=WebAppInfo(url=URL + "/")))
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
    app = web.Application(client_max_size=3 * 1024 * 1024)
    app["bot"], app["dp"] = bot, dp
    app["secret"] = sha256(("webhook" + TOKEN).encode()).hexdigest()
    app.router.add_get("/", index)
    app.router.add_get("/health", health)
    app.router.add_get("/api/shop", api_shop)
    app.router.add_post("/api/me", api_me)
    app.router.add_post("/api/orders", api_orders)
    app.router.add_post("/api/order", api_order)
    app.router.add_static("/img", BASE / "web" / "img")
    app.router.add_static("/lib", BASE / "web" / "lib")
    SimpleRequestHandler(dp, bot, secret_token=app["secret"]).register(app, path="/webhook")
    app.on_startup.append(on_start)
    app.cleanup_ctx.append(keep_awake)
    app.on_shutdown.append(on_stop)
    setup_application(app, dp, bot=bot)
    return app


def make_preview() -> web.Application:
    """Token hali yozilmagan: do'kon ko'rinadi, lekin bot va buyurtma ishlamaydi."""
    async def off(_: web.Request) -> web.Response:
        return web.json_response({"error": "Bot hali ulanmagan."}, status=503)

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/health", health)
    app.router.add_get("/api/shop", api_shop)
    app.router.add_post("/api/me", off)
    app.router.add_post("/api/orders", off)
    app.router.add_post("/api/order", off)
    app.router.add_static("/img", BASE / "web" / "img")
    app.router.add_static("/lib", BASE / "web" / "lib")
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not TOKEN:
        log.warning("BOT_TOKEN yo'q: faqat do'kon ko'rinadi. Tokenni yozib, qayta ishga tushiring.")
        web.run_app(make_preview(), host="0.0.0.0", port=PORT)
        return
    dp = Dispatcher()
    dp.include_router(router)
    web.run_app(make_app(Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML")), dp), host="0.0.0.0", port=PORT)


if __name__ == "__main__":
    main()
