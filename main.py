"""Shirinlik do'koni: Telegram bot + mini app (bitta dastur).

Ishga tushirish:  python main.py
Sozlamalar .env faylida, mahsulot va narxlar products.json faylida.
"""
import asyncio
import json
import logging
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
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           MenuButtonWebApp, Message, WebAppInfo)
from aiogram.utils.web_app import safe_parse_webapp_init_data
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web
from dotenv import load_dotenv

BASE = Path(__file__).parent
load_dotenv(BASE / ".env")

TOKEN = os.getenv("BOT_TOKEN", "").strip()
# Render manzilni RENDER_EXTERNAL_URL orqali o'zi beradi
URL = (os.getenv("WEBAPP_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
ADMIN = os.getenv("ADMIN_CHAT_ID", "").strip().strip("0") and os.getenv("ADMIN_CHAT_ID", "").strip()  # 0 = hali ulanmagan
PORT = int(os.getenv("PORT", "8080"))
MODE = os.getenv("BOT_MODE", "webhook").strip()       # webhook yoki polling
DB_PATH = os.getenv("DB_PATH", str(BASE / "orders.db"))

TASHKENT = timezone(timedelta(hours=5))
log = logging.getLogger("tortbot")
router = Router()

STATUS = {
    "ok": ("✅ Qabul qilindi", "Buyurtmangiz qabul qilindi. Belgilangan kunga tayyorlaymiz."),
    "ready": ("🎂 Tayyor", "Buyurtmangiz tayyor bo'ldi."),
    "way": ("🚗 Yo'lda", "Buyurtmangiz yo'lga chiqdi."),
    "no": ("❌ Rad etildi", "Afsuski, bu buyurtmani bajara olmaymiz. Do'kon siz bilan bog'lanadi."),
}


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
    return con


def query(sql: str, *args) -> list[sqlite3.Row]:
    con = db()
    try:
        with con:
            return con.execute(sql, args).fetchall()
    finally:
        con.close()


def som(n: int) -> str:
    return f"{n:,}".replace(",", " ") + " so'm"


def now() -> datetime:
    return datetime.now(TASHKENT)


# ---------- buyurtmani tekshirish ----------
class BadOrder(Exception):
    """Mijozga ko'rsatiladigan xato."""


def build_order(data: dict) -> dict:
    """Mini appdan kelgan ma'lumotni tekshiradi. Narx faqat products.json dan olinadi."""
    s = shop()
    goods = {g["id"]: g for g in s["goods"]}
    raw = data.get("items")
    if not isinstance(raw, list) or not raw or len(raw) > 50:
        raise BadOrder("Savat bo'sh.")
    items, total = [], 0
    for it in raw:
        g = goods.get(str(it.get("id"))) if isinstance(it, dict) else None
        q = it.get("q") if isinstance(it, dict) else None
        if g is None:
            raise BadOrder("Savatdagi mahsulot endi sotuvda yo'q. Savatni yangilang.")
        if type(q) is not int or not 1 <= q <= 50:
            raise BadOrder("Mahsulot soni 1 dan 50 gacha bo'lsin.")
        items.append((g["name"], q, g["price"] * q))
        total += g["price"] * q

    def text(key: str, limit: int) -> str:
        return str(data.get(key) or "").strip()[:limit]

    name, phone, address = text("name", 60), text("phone", 25), text("address", 200)
    if not name:
        raise BadOrder("Ismingizni yozing.")
    if not 9 <= len(re.sub(r"\D", "", phone)) <= 15:
        raise BadOrder("Telefon raqamingizni to'liq yozing.")
    try:
        day = date.fromisoformat(text("date", 10))
    except ValueError:
        raise BadOrder("Sanani tanlang.") from None
    today = now().date()
    if not today < day <= today + timedelta(days=90):
        raise BadOrder("Ertadan boshlab 90 kun ichidagi sanani tanlang.")
    hour = text("time", 5)
    if hour not in s["hours"]:
        raise BadOrder("Soatni tanlang.")
    delivery = data.get("delivery") is True
    if delivery and not address:
        raise BadOrder("Yetkazib berish manzilini yozing.")
    if delivery:
        total += s["delivery"]
    return dict(items=items, total=total, name=name, phone=phone, day=day, hour=hour,
                delivery=s["delivery"] if delivery else None, address=address)


def order_text(o: dict) -> str:
    lines = [f"• {escape(n)} × {q} = {som(p)}" for n, q, p in o["items"]]
    if o["delivery"] is not None:
        lines += [f"• Yetkazish = {som(o['delivery'])}"]
    return "\n".join(lines + [
        f"<b>Jami: {som(o['total'])}</b>", "",
        f"📅 {o['day']:%d.%m.%Y}, soat {o['hour']}",
        f"👤 {escape(o['name'])}", f"📞 {escape(o['phone'])}",
        f"📍 {escape(o['address'])}" if o["delivery"] is not None else "🏪 O'zi olib ketadi"])


def status_keyboard(oid: str, uid: int) -> InlineKeyboardMarkup:
    b = [InlineKeyboardButton(text=v[0], callback_data=f"st:{k}:{oid}:{uid}") for k, v in STATUS.items()]
    return InlineKeyboardMarkup(inline_keyboard=[b[:2], b[2:]])


# ---------- bot ----------
@router.message(CommandStart())
async def start(m: Message) -> None:
    kb = None
    if URL.startswith("https://") and m.chat.type == "private":
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🍰 Do'konni ochish", web_app=WebAppInfo(url=URL + "/"))]])
    await m.answer(f"Assalomu alaykum, {escape(m.from_user.first_name)}!\n\n"
                   "Kekslar, tortlar va shirinliklarni shu yerning o'zida tanlab, buyurtma bering.\n\n"
                   "/buyurtmalar — buyurtmalaringiz", reply_markup=kb)


@router.message(Command("id"))
async def chat_id(m: Message) -> None:
    await m.answer(f"Shu chat raqami: <code>{m.chat.id}</code>")


@router.message(Command("buyurtmalar"))
async def my_orders(m: Message) -> None:
    rows = query("SELECT * FROM orders WHERE user_id=? ORDER BY created DESC LIMIT 5", m.from_user.id)
    if not rows:
        await m.answer("Hozircha buyurtma yo'q.")
        return
    await m.answer("\n\n".join(
        f"<b>№{r['id']}</b> — {STATUS[r['status']][0] if r['status'] in STATUS else '🕓 Kutilmoqda'}\n{r['body']}"
        for r in rows))


@router.message(Command("bugun"))
async def today_orders(m: Message) -> None:
    """Do'kon egasi uchun: bugun topshiriladigan buyurtmalar."""
    if str(m.chat.id) != ADMIN:
        return
    rows = query("SELECT * FROM orders WHERE day=? AND status!='no' ORDER BY created", now().date().isoformat())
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
    label, note = STATUS[key]
    try:
        await bot.send_message(int(uid), f"<b>№{oid}</b> — {label}\n{note}")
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


# ---------- sayt (mini app) ----------
last_orders: dict[int, list[float]] = {}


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
    return web.json_response(shop(), headers={"Cache-Control": "no-cache"})


async def api_me(req: web.Request) -> web.Response:
    uid = check_user((await read_json(req)).get("initData"))
    row = query("SELECT phone FROM users WHERE id=?", uid)
    return web.json_response({"phone": row[0]["phone"] if row else ""})


async def api_order(req: web.Request) -> web.Response:
    data = await read_json(req)
    try:
        uid = check_user(data.get("initData"))
    except web.HTTPUnauthorized:
        return web.json_response({"error": "Oynani yopib, botdan qaytadan oching."}, status=401)
    try:
        o = build_order(data)
    except BadOrder as e:
        return web.json_response({"error": str(e)}, status=400)
    if not ADMIN:
        return web.json_response({"error": "Do'kon hali buyurtma qabul qilishga ulanmagan."}, status=503)

    recent = [t for t in last_orders.get(uid, []) if time.monotonic() - t < 60]
    if len(recent) >= 3:
        return web.json_response({"error": "Juda tez-tez yuboryapsiz. Bir daqiqadan keyin urinib ko'ring."}, status=429)
    last_orders[uid] = recent + [time.monotonic()]

    oid = f"{now():%d%m}-{''.join(random.choices('ABCDEFGHJKLMNPQRSTUVWXYZ23456789', k=4))}"
    body, bot = order_text(o), req.app["bot"]
    try:
        await bot.send_message(int(ADMIN), f"🆕 <b>Yangi buyurtma №{oid}</b>\n\n{body}\n\n"
                               f'<a href="tg://user?id={uid}">Mijozga yozish</a>',
                               reply_markup=status_keyboard(oid, uid))
    except Exception:
        log.exception("buyurtma do'konga bormadi")
        return web.json_response({"error": "Buyurtma do'konga yetib bormadi. Birozdan keyin qayta urinib ko'ring."}, status=502)
    query("INSERT INTO orders VALUES(?,?,?,?,?,?,?)", oid, uid, now().isoformat(), o["day"].isoformat(),
          o["total"], "new", body)
    try:
        await bot.send_message(uid, f"Buyurtmangiz do'konga yuborildi. <b>№{oid}</b>\n\n{body}\n\n"
                               "Do'kon tasdiqlashi bilan shu yerga xabar keladi.")
    except Exception:
        log.warning("mijozga tasdiq bormadi: %s", uid)
    return web.json_response({"id": oid, "total": o["total"]})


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
    app = web.Application(client_max_size=64 * 1024)
    app["bot"], app["dp"] = bot, dp
    app["secret"] = sha256(("webhook" + TOKEN).encode()).hexdigest()
    app.router.add_get("/", index)
    app.router.add_get("/api/shop", api_shop)
    app.router.add_post("/api/me", api_me)
    app.router.add_post("/api/order", api_order)
    app.router.add_static("/img", BASE / "web" / "img")
    SimpleRequestHandler(dp, bot, secret_token=app["secret"]).register(app, path="/webhook")
    app.on_startup.append(on_start)
    app.on_shutdown.append(on_stop)
    setup_application(app, dp, bot=bot)
    return app


def make_preview() -> web.Application:
    """Token hali yozilmagan: do'kon ko'rinadi, lekin bot va buyurtma ishlamaydi."""
    async def off(_: web.Request) -> web.Response:
        return web.json_response({"error": "Bot hali ulanmagan."}, status=503)

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/api/shop", api_shop)
    app.router.add_post("/api/me", off)
    app.router.add_post("/api/order", off)
    app.router.add_static("/img", BASE / "web" / "img")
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
