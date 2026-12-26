"""Do'kon egasi uchun boshqaruv: botdagi /admin menyusi, saytdagi /admin sahifasi, zaxira nusxa va eslatmalar."""
import asyncio
import base64
import csv
import io
import json
import re
import sqlite3
import time
from collections import Counter
from contextlib import suppress
from datetime import date, timedelta
from html import escape

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import BaseFilter, Command, CommandObject, CommandStart
from aiogram.types import (BufferedInputFile, CallbackQuery, ForceReply, InlineKeyboardButton, InlineKeyboardMarkup,
                           InputMediaDocument, Message, WebAppInfo)
from aiohttp import web

import main as core
from main import kv, log, query, som

router = Router()
MAX_PRICE = 100_000_000
CLOSED = ("no", "wait", "exp")       # savdoga qo'shilmaydigan holatlar


# ---------- kim ega ----------
_members: dict[int, tuple[float, bool]] = {}


async def is_admin(bot: Bot, uid: int) -> bool:
    """ADMIN_CHAT_ID yoki ADMIN_IDS dagi odam. Do'kon chati guruh bo'lsa, guruh administratorlari."""
    if str(uid) == core.ADMIN or str(uid) in core.ADMIN_IDS:
        return True
    if not core.ADMIN or not core.ADMIN.startswith("-"):
        return False
    seen = _members.get(uid)
    if seen and time.monotonic() - seen[0] < 300:
        return seen[1]
    try:
        ok = (await bot.get_chat_member(int(core.ADMIN), uid)).status in ("creator", "administrator")
    except Exception:
        ok = False
    _members[uid] = (time.monotonic(), ok)
    return ok


class Owner(BaseFilter):
    async def __call__(self, e: Message | CallbackQuery, bot: Bot) -> bool:
        return bool(e.from_user) and await is_admin(bot, e.from_user.id)


# ---------- ma'lumotni o'zgartirish ----------
class Bad(Exception):
    """Egasiga ko'rsatiladigan xato."""


def today() -> date:
    return core.now().date()


def save(s: dict) -> None:
    kv("shop", json.dumps(s, ensure_ascii=False))


def find(s: dict, gid: str) -> dict:
    g = next((g for g in s["goods"] if g["id"] == gid), None)
    if g is None:
        raise Bad("Bu mahsulot topilmadi. Ro'yxatni yangilang.")
    return g


def to_price(v) -> int:
    n = v if type(v) is int else int(re.sub(r"\D", "", str(v))[:12] or 0)
    if not 500 <= n <= MAX_PRICE:
        raise Bad("Narxni so'mda, raqam bilan yozing. Masalan: 185000")
    return n


def text(d: dict, key: str, limit: int, need: str = "") -> str:
    v = " ".join(str(d.get(key) or "").split())[:limit]
    if need and not v:
        raise Bad(need)
    return v


def number(d: dict, key: str, lo: float, hi: float, what: str) -> float:
    v = d.get(key)
    if type(v) not in (int, float) or not lo <= v <= hi:
        raise Bad(f"{what}: {lo:.0f} dan {hi:.0f} gacha bo'lsin.")
    return v


def from_price(g: dict) -> int:
    return min(x["price"] for x in g["sizes"]) if g.get("sizes") else g["price"]


def add_photo(raw: bytes) -> str:
    if not raw.startswith(b"\xff\xd8") or len(raw) > 700_000:
        raise Bad("Rasm saqlanmadi. Boshqa rasm tanlang.")
    pid = core.sha256(raw).hexdigest()[:20]
    query("INSERT OR REPLACE INTO photos(id, data) VALUES(?,?)", pid, raw)
    return pid


def clean_photos(s: dict) -> None:
    """Endi hech qaysi tortda ishlatilmayotgan suratlarni o'chiradi."""
    used = {g.get(k) for g in s["goods"] for k in ("photo", "photo2")} | {w.get("pic") for w in waiting.values()}
    for r in query("SELECT id FROM photos"):
        if r["id"] not in used:
            query("DELETE FROM photos WHERE id=?", r["id"])


def photo_in(value) -> str:
    try:
        return add_photo(base64.b64decode(str(value).split(",", 1)[-1], validate=True))
    except ValueError:
        raise Bad("Rasm ochilmadi. Boshqa rasm tanlang.") from None


def new_good(s: dict) -> dict:
    g = {"id": f"g{int(time.time() * 1000):x}"}
    s["goods"].append(g)
    return g


LAYERS = ("biskvit", "qizil", "shoko", "krem", "oqkrem", "kakao", "malina", "qulupnay", "banan", "glazur")


def save_good(d: dict) -> str:
    """Paneldagi formadan kelgan mahsulotni tekshirib yozadi."""
    s = core.shop()
    new = not d.get("id")
    g = new_good(s) if new else find(s, str(d["id"]))
    g["name"], g["name_ru"] = text(d, "name", 60, "Nomini yozing."), text(d, "name_ru", 60)
    for k in ("about", "about_ru", "inside", "inside_ru"):
        g[k] = text(d, k, 200)
    if d.get("cat") not in [c["id"] for c in s["cats"] if c["id"] != "all"]:
        raise Bad("Bo'limni tanlang.")
    g["cat"], g["vip"] = d["cat"], d["cat"] == "vip"
    sizes, seen = [], {x["id"]: x for x in g.get("sizes") or []}
    for i, x in enumerate((d.get("sizes") or [])[:12]):
        name = text(x, "name", 40, "Har bir o'lchamning nomini yozing. Masalan: 6 kishilik")
        old = seen.get(str(x.get("id")))
        people = re.fullmatch(r"(\d+) kishilik", name)
        ru = f"На {people[1]} человек" if people else old["name_ru"] if old and old["name"] == name and old.get("name_ru") else name
        sizes.append({"id": old["id"] if old else f"s{int(time.time() * 1000):x}{i}", "name": name, "name_ru": ru, "price": to_price(x.get("price"))})
    g.pop("sizes", None)
    g.pop("price", None)
    if sizes:
        g["sizes"] = sizes
    else:
        g["price"] = to_price(d.get("price"))
    layers = [{"t": x["t"], "name": text(x, "name", 40, "Qatlam nomi yo'q."), "name_ru": text(x, "name_ru", 40)}
              for x in (d.get("layers") or [])[:14] if isinstance(x, dict) and x.get("t") in LAYERS]
    g.pop("layers", None)
    if len(layers) >= 2:
        g["layers"] = layers
    elif layers:
        raise Bad("Tort kesimi uchun kamida ikkita qatlam tanlang yoki hammasini olib tashlang.")
    if d.get("img"):
        g["photo"] = photo_in(d["img"])
        g.pop("photo2", None)
    if d.get("img2"):
        g["photo2"] = photo_in(d["img2"])
    if new and not g.get("photo"):
        raise Bad("Surat qo'shing: mijoz suratsiz mahsulotni kam oladi.")
    g["off"] = bool(d.get("off"))
    save(s)
    clean_photos(s)
    return g["id"]


def set_off(gid: str, off: bool) -> None:
    s = core.shop()
    find(s, gid)["off"] = off
    save(s)


def delete_good(gid: str) -> None:
    s = core.shop()
    s["goods"].remove(find(s, gid))
    save(s)
    clean_photos(s)


def move_good(gid: str, up: bool) -> None:
    """O'z bo'limi ichida bir pog'ona yuqoriga yoki pastga."""
    s = core.shop()
    g = find(s, gid)
    same = [i for i, x in enumerate(s["goods"]) if x["cat"] == g["cat"]]
    at = same.index(s["goods"].index(g)) + (-1 if up else 1)
    if 0 <= at < len(same):
        i, j = s["goods"].index(g), same[at]
        s["goods"][i], s["goods"][j] = s["goods"][j], s["goods"][i]
        save(s)


def day_state(s: dict, d: str) -> str:
    """open: hammasi ochiq, pickup: faqat olib ketish, closed: yopiq."""
    h = s.get("holiday")
    if h and d <= h["until"]:
        out, off = d not in h["pickup"], d not in h["delivery"]
    else:
        out = off = False
    if out or d in s["closed_dates"]:
        return "closed"
    return "pickup" if off or d in s["delivery"]["off_dates"] else "open"


def set_day(d: str, state: str) -> None:
    if state not in ("open", "pickup", "closed") or not re.fullmatch(r"\d{4}-\d\d-\d\d", d):
        raise Bad("Kun noto'g'ri.")
    s = core.shop()
    now = today().isoformat()
    put = lambda items, on: sorted({x for x in items if x != d and x >= now} | ({d} if on else set()))
    h = s.get("holiday")
    if h and d <= h["until"]:
        h["pickup"], h["delivery"] = put(h["pickup"], state != "closed"), put(h["delivery"], state == "open")
        s["closed_dates"], s["delivery"]["off_dates"] = put(s["closed_dates"], False), put(s["delivery"]["off_dates"], False)
    else:
        s["closed_dates"], s["delivery"]["off_dates"] = put(s["closed_dates"], state == "closed"), put(s["delivery"]["off_dates"], state == "pickup")
    save(s)


def save_settings(d: dict) -> None:
    """Faqat yuborilgan bo'limlarni yangilaydi."""
    s = core.shop()
    clock = lambda v: v if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(v or "")) else None
    if "paused" in d:
        s["paused"] = d["paused"] is True
    if "phone2_required" in d:
        s["phone2_required"] = d["phone2_required"] is True
    if "brand" in d:
        s["brand"] = text(d, "brand", 40, "Do'kon nomini yozing.")
    if "hours" in d:
        s["hours"] = sorted({h for h in d["hours"] if clock(h)}) if isinstance(d["hours"], list) else []
        if not s["hours"]:
            raise Bad("Kamida bitta soatni tanlang.")
    if isinstance(d.get("delivery"), dict):
        x = d["delivery"]
        s["delivery"].update(per_km=int(number(x, "per_km", 0, 1_000_000, "Har km narxi")), max_km=number(x, "max_km", 1, 500, "Eng uzoq masofa"))
        if "free_km" in x:
            s["delivery"]["free_km"] = number(x, "free_km", 0, 500, "Bepul masofa")
    if isinstance(d.get("branches"), list):
        out = []
        for i, b in enumerate(d["branches"][:30]):
            op, cl = clock(b.get("open")), clock(b.get("close"))
            if not op or not cl or op >= cl:
                raise Bad("Filial ish vaqtini to'g'ri yozing: ochilish yopilishdan oldin bo'lsin.")
            phone = text(b, "phone", 25)
            if not 9 <= len(core.digits(phone)) <= 15:
                raise Bad("Filial telefonini to'liq yozing.")
            out.append({"id": text(b, "id", 30) or f"b{int(time.time() * 1000):x}{i}", "name": text(b, "name", 60, "Filial nomini yozing."),
                        "name_ru": text(b, "name_ru", 60), "address": text(b, "address", 150, "Filial manzilini yozing."),
                        "address_ru": text(b, "address_ru", 150), "lat": number(b, "lat", -90, 90, "Kenglik"), "lng": number(b, "lng", -180, 180, "Uzunlik"),
                        "open": op, "close": cl, "phone": phone})
        if not out:
            raise Bad("Kamida bitta filial qolsin.")
        s["branches"] = out
    if "season" in d:
        x = d["season"]
        if x is None:
            s["season"] = None
        else:
            until = text(x, "until", 10)
            if not re.fullmatch(r"\d{4}-\d\d-\d\d", until):
                raise Bad("Banner tugaydigan kunni tanlang.")
            old = s.get("season") or {"cat": "tort", "img": "chocob"}
            s["season"] = old | {"title": text(x, "title", 50, "Banner sarlavhasini yozing."), "title_ru": text(x, "title_ru", 50),
                                 "text": text(x, "text", 120), "text_ru": text(x, "text_ru", 120), "until": until}
    save(s)


# ---------- buyurtmalar va hisobot ----------
def orders(where: str = "1=1", *args) -> list[dict]:
    rows = query("SELECT orders.*, users.phone AS uphone FROM orders LEFT JOIN users ON users.id=orders.user_id "
                 f"WHERE data IS NOT NULL AND {where}", *args)
    return [json.loads(r["data"]) | {"id": r["id"], "uid": r["user_id"], "status": core.shown_status(r), "paid": bool(r["paid"]),
                                     "created": r["created"], "checked": r["uphone"]} for r in rows]


def due(day: date) -> list[dict]:
    """Shu kuni topshiriladigan, hali topshirilmagan buyurtmalar, soat bo'yicha."""
    return sorted((o for o in orders("day=?", day.isoformat()) if o["status"] not in CLOSED + ("done",)), key=lambda o: o["hour"])


def report(days: int) -> dict:
    """Oxirgi N kunda tushgan buyurtmalar bo'yicha savdo."""
    start = today() - timedelta(days=days - 1)
    per = {(start + timedelta(days=i)).isoformat(): [0, 0] for i in range(days)}
    count, total, refused, goods = 0, 0, 0, Counter()
    money = Counter()
    for o in orders("created>=?", start.isoformat()):
        if o["status"] in CLOSED:
            refused += o["status"] == "no"
            continue
        count, total = count + 1, total + o["total"]
        d = per.get(o["created"][:10])
        if d:
            d[0], d[1] = d[0] + 1, d[1] + o["total"]
        for it in o["items"]:
            goods[it["name"]] += it["q"]
            money[it["name"]] += it["sum"]
    return {"days": days, "count": count, "total": total, "avg": round(total / count) if count else 0, "refused": refused,
            "per": [[k, *v] for k, v in per.items()], "goods": [[n, q, money[n]] for n, q in goods.most_common(10)]}


def sheet(days: int) -> bytes:
    """Excel ochadigan jadval."""
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Raqam", "Tushgan vaqti", "Topshirish kuni", "Soat", "Holat", "Ism", "Telefon", "Mahsulotlar", "Usul", "Manzil", "To'lov", "Jami (so'm)"])
    safe = lambda v: "'" + v if str(v)[:1] in "=+-@\t" and not re.fullmatch(r"\+?[\d ()-]+", str(v)) else v   # Excel formula deb o'qimasin
    for o in sorted(orders("created>=?", (today() - timedelta(days=days - 1)).isoformat()), key=lambda o: o["created"]):
        w.writerow([safe(x) for x in (
            o["id"], o["created"][:16].replace("T", " "), o["day"], o["hour"] or "kun bo'yi", core.status_label(o["status"], "uz"), o["name"], o["phone"],
            ", ".join(f"{i['name']}{' (' + ', '.join(x['name'] for x in i['options']) + ')' if i['options'] else ''} x {i['q']}" for i in o["items"]),
            "Yetkazish" if "fee" in o else "Olib ketish", o["address"] if "fee" in o else o["branch"]["name"], core.PAY[o["pay"]][0], o["total"])])
    return ("\ufeffsep=;\r\n" + out.getvalue()).encode("utf-8")


async def send_sheet(bot: Bot, chat: int, days: int) -> None:
    await bot.send_document(chat, BufferedInputFile(sheet(days), f"buyurtmalar-{today()}.csv"), caption=f"Oxirgi {days} kunlik buyurtmalar. Excelda ochiladi.")


# ---------- sayt: /admin ----------
async def page(_: web.Request) -> web.FileResponse:
    return web.FileResponse(core.BASE / "web" / "admin.html", headers={"Cache-Control": "no-cache"})


async def photo(req: web.Request) -> web.Response:
    row = query("SELECT data FROM photos WHERE id=?", req.match_info["id"])
    if not row:
        raise web.HTTPNotFound()
    return web.Response(body=row[0]["data"], content_type="image/jpeg", headers={"Cache-Control": "public, max-age=31536000, immutable"})


async def api(req: web.Request) -> web.Response:
    d, bot, act = await core.read_json(req), req.app["bot"], req.match_info["act"]
    uid = core.check_user(d.get("initData"))
    if not await is_admin(bot, uid):
        return web.json_response({"error": "Bu sahifa faqat do'kon egasi uchun.", "id": uid}, status=403)
    out: dict = {}
    try:
        gid = str(d.get("id") or "")
        if act == "status":
            row = query("SELECT user_id FROM orders WHERE id=?", gid)
            if not row or d.get("key") not in core.STATUS:
                raise Bad("Buyurtma topilmadi.")
            out["told"] = await core.change_status(bot, gid, row[0]["user_id"], d["key"])
        elif act == "write":
            row, msg = query("SELECT user_id FROM orders WHERE id=?", gid), str(d.get("text") or "").strip()[:1000]
            if not row or not msg:
                raise Bad("Xabarni yozing.")
            try:
                await bot.send_message(row[0]["user_id"], f"💬 <b>Do'kon xabari</b> (№{gid})\n\n{escape(msg)}")
            except Exception:
                raise Bad("Xabar bormadi: mijoz botni to'xtatgan bo'lishi mumkin. Telefon qiling.") from None
        elif act == "good":
            out["id"] = save_good(d.get("good") or {})
        elif act == "off":
            set_off(gid, d.get("off") is True)
        elif act == "delete":
            delete_good(gid)
        elif act == "move":
            move_good(gid, d.get("up") is True)
        elif act == "day":
            set_day(str(d.get("day")), str(d.get("state")))
        elif act == "settings":
            save_settings(d.get("set") or {})
        elif act in ("report", "sheet"):
            days = d.get("days") if d.get("days") in (1, 7, 30, 90) else 7
            if act == "report":
                return web.json_response(report(days))
            await send_sheet(bot, uid, days)
        elif act != "data":
            raise web.HTTPNotFound()
    except Bad as e:
        return web.json_response({"error": str(e)}, status=400)
    except (TypeError, KeyError, ValueError, AttributeError):
        log.exception("admin so'rovi noto'g'ri: %s", act)
        return web.json_response({"error": "Ma'lumot to'liq emas. Sahifani yangilang."}, status=400)
    s = core.shop()
    t = today()
    return web.json_response(out | {
        "shop": s, "today": t.isoformat(), "connected": bool(core.ADMIN),
        "days": [[(t + timedelta(days=i)).isoformat(), day_state(s, (t + timedelta(days=i)).isoformat())] for i in range(1, 36)],
        "orders": orders("(created>=? OR day>=?) ORDER BY created DESC LIMIT 600", (t - timedelta(days=60)).isoformat(), t.isoformat())})


# ---------- bot: /admin ----------
waiting: dict[int, dict] = {}        # egasi hozir nima yozishi kutilyapti
DAYS = ("Du", "Se", "Cho", "Pay", "Ju", "Sha", "Yak")


def b(label: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=label, callback_data="a:" + data)


def kb(*rows: list) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[r for r in rows if r])


HOME = [b("‹ Boshqaruv", "home")]


def view_home(private: bool) -> tuple[str, InlineKeyboardMarkup]:
    s, t = core.shop(), today()
    new, now, tom = orders("status='new'"), due(t), due(t + timedelta(days=1))
    off = [g["name"] for g in s["goods"] if g.get("off")]
    lines = [f"<b>⚙️ {escape(s['brand'])}: boshqaruv</b>", "",
             f"🆕 Javob kutyapti: <b>{len(new)}</b>", f"📅 Bugun topshiriladi: <b>{len(now)}</b>", f"🗓 Ertaga: <b>{len(tom)}</b>",
             "⏸ <b>Buyurtma qabul qilish to'xtatilgan</b>" if s.get("paused") else "🟢 Buyurtma qabul qilinyapti"]
    if off:
        lines.append(f"🚫 Tugagan: {escape(', '.join(off))}")
    if not private:
        lines.append("\n🖥 Qulay panel: botning shaxsiy chatida /admin yozing.")
    open_panel = [InlineKeyboardButton(text="🖥 Qulay panelni ochish", web_app=WebAppInfo(url=core.URL + "/admin"))]
    return "\n".join(lines), kb(
        open_panel if private and core.URL.startswith("https://") else [],
        [b(f"🆕 Yangi ({len(new)})", "list:new"), b(f"📅 Bugun ({len(now)})", "list:0")],
        [b(f"🗓 Ertaga ({len(tom)})", "list:1"), b("📊 Hisobot", "rep:7")],
        [b("🍰 Tortlar va narxlar", "goods"), b("➕ Tort qo'shish", "add")],
        [b("📆 Yopiq kunlar", "days"), b("▶️ Qabulni yoqish" if s.get("paused") else "⏸ Qabulni to'xtatish", "pause")])


def view_list(kind: str) -> tuple[str, InlineKeyboardMarkup]:
    items = orders("status='new' ORDER BY created") if kind == "new" else due(today() + timedelta(days=int(kind)))
    head = {"new": "🆕 Javob kutayotgan buyurtmalar", "0": "📅 Bugun topshiriladi", "1": "🗓 Ertaga topshiriladi"}[kind]
    text_ = f"<b>{head}: {len(items)} ta</b>"
    if items and kind != "new":
        text_ += "\n\n<b>Tayyorlash kerak:</b>\n" + "\n".join(f"• {escape(n)} — {q} ta" for n, q in bake(items).most_common(40))
    text_ += "\n\nKo'rish uchun buyurtmani bosing." if items else "\n\nHozircha yo'q."
    rows = [[b(f"№{o['id']} · {o['day'][8:]}.{o['day'][5:7]} {o['hour'] or 'kun bo‘yi'} · {som(o['total'])}", f"order:{o['id']}")] for o in items[:40]]
    return text_, kb(*rows, HOME)


def bake(items: list[dict]) -> Counter:
    c = Counter()
    for o in items:
        for i in o["items"]:
            c[i["name"] + (f", {i['options'][0]['name']}" if i.get("size") else "")] += i["q"]
    return c


def view_goods() -> tuple[str, InlineKeyboardMarkup]:
    s = core.shop()
    rows = [[b(f"{'🚫' if g.get('off') else '🟢'} {g['name']} · {som(from_price(g))}{'dan' if g.get('sizes') else ''}", f"g:{g['id']}")] for g in s["goods"][:90]]
    return "<b>🍰 Tortlar va narxlar</b>\n\nO'zgartirish uchun birini bosing.\n🟢 sotuvda, 🚫 tugagan", kb(*rows, [b("➕ Tort qo'shish", "add")], HOME)


def view_good(gid: str) -> tuple[str, InlineKeyboardMarkup]:
    g = find(core.shop(), gid)
    price = "\n".join(f"• {escape(x['name'])}: <b>{som(x['price'])}</b>" for x in g["sizes"]) if g.get("sizes") else f"Narxi: <b>{som(g['price'])}</b>"
    return (f"<b>{escape(g['name'])}</b>\n{'🚫 Tugagan, mijoz buyurtma bera olmaydi' if g.get('off') else '🟢 Sotuvda'}\n\n{price}",
            kb([b("🟢 Sotuvga qaytarish" if g.get("off") else "🚫 Tugadi", f"off:{gid}")],
               [b("💰 Narxini o'zgartirish", f"price:{gid}"), b("🖼 Suratini almashtirish", f"pic:{gid}")],
               [b("🗑 O'chirish", f"del:{gid}")], [b("‹ Tortlar", "goods"), *HOME]))


def view_days() -> tuple[str, InlineKeyboardMarkup]:
    s, mark = core.shop(), {"open": "🟢", "pickup": "🏪", "closed": "🚫"}
    cells = []
    for i in range(1, 22):
        d = today() + timedelta(days=i)
        cells.append(b(f"{mark[day_state(s, d.isoformat())]} {d.day}.{d.month:02} {DAYS[d.weekday()]}", f"day:{d.isoformat()}"))
    return ("<b>📆 Yopiq kunlar</b>\n\nKunni bossangiz, holati almashadi:\n🟢 ochiq → 🏪 faqat olib ketish → 🚫 yopiq",
            kb(*(cells[i:i + 3] for i in range(0, 21, 3)), HOME))


def view_report(days: int) -> tuple[str, InlineKeyboardMarkup]:
    r = report(days)
    name = {1: "Bugun", 7: "Oxirgi 7 kun", 30: "Oxirgi 30 kun"}[days]
    lines = [f"<b>📊 {name}</b>", "", f"Buyurtmalar: <b>{r['count']}</b>", f"Savdo: <b>{som(r['total'])}</b>", f"O'rtacha buyurtma: <b>{som(r['avg'])}</b>",
             f"Rad etilgan: {r['refused']}"]
    if r["goods"]:
        lines += ["", "<b>Ko'p olingan:</b>"] + [f"{i}. {escape(n)} — {q} ta, {som(m)}" for i, (n, q, m) in enumerate(r["goods"][:5], 1)]
    return "\n".join(lines), kb([b(("• " if days == k else "") + v, f"rep:{k}") for k, v in ((1, "Bugun"), (7, "7 kun"), (30, "30 kun"))],
                                [b("📄 Excel fayl olish", f"sheet:{days}")], HOME)


async def show(c: CallbackQuery, view: tuple[str, InlineKeyboardMarkup]) -> None:
    if isinstance(c.message, Message) and c.message.text:
        try:
            await c.message.edit_text(view[0], reply_markup=view[1], disable_web_page_preview=True)
            return
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return
    await c.bot.send_message(c.message.chat.id if c.message else c.from_user.id, view[0], reply_markup=view[1], disable_web_page_preview=True)


async def ask(bot: Bot, chat: int, uid: int, state: dict, words: str) -> None:
    waiting[uid] = state | {"chat": chat}
    await bot.send_message(chat, words + "\n\nBekor qilish uchun /bekor yozing.", reply_markup=ForceReply(input_field_placeholder="Shu yerga yozing"))


@router.message(Command("admin"), Owner())
async def open_admin(m: Message) -> None:
    waiting.pop(m.from_user.id, None)
    v = view_home(m.chat.type == "private")
    await m.answer(v[0], reply_markup=v[1])


@router.message(CommandStart(deep_link=True), F.chat.type == "private", Owner())
async def start_admin(m: Message, command: CommandObject) -> None:
    if command.args != "admin":
        raise SkipHandler
    await open_admin(m)


@router.message(Command("admin"))
async def not_admin(m: Message) -> None:
    await m.answer("Bu bo'lim faqat do'kon egasi uchun.\n\nDo'kon sizniki bo'lsa, raqamingizni sozlamaga yozish kerak: "
                   f"<code>{m.from_user.id}</code>")


@router.message(Command("bekor"), Owner())
async def cancel(m: Message) -> None:
    waiting.pop(m.from_user.id, None)
    v = view_home(m.chat.type == "private")
    await m.answer("Bekor qilindi.\n\n" + v[0], reply_markup=v[1])


@router.callback_query(F.data.startswith("a:"))
async def press(c: CallbackQuery, bot: Bot) -> None:
    if not await is_admin(bot, c.from_user.id):
        await c.answer("Bu tugma faqat do'kon egasi uchun.", show_alert=True)
        return
    act, _, v = c.data[2:].partition(":")
    chat, uid, told = c.message.chat.id if c.message else c.from_user.id, c.from_user.id, None
    private = not c.message or c.message.chat.type == "private"
    try:
        if act == "home":
            await show(c, view_home(private))
        elif act == "list":
            await show(c, view_list(v))
        elif act == "order":
            r = orders("orders.id=?", v)
            if not r:
                raise Bad("Buyurtma topilmadi.")
            keys = core.status_keyboard(v, r[0]["uid"]).inline_keyboard
            await show(c, (core.shop_text(v, r[0]["uid"], r[0], r[0]["paid"], r[0]["status"]), kb(*keys, HOME)))
        elif act == "goods":
            await show(c, view_goods())
        elif act == "g":
            await show(c, view_good(v))
        elif act == "off":
            off = not find(core.shop(), v).get("off")
            set_off(v, off)
            told = "Tugagan deb belgilandi" if off else "Sotuvga qaytdi"
            await show(c, view_good(v))
        elif act == "price":
            g = find(core.shop(), v)
            if g.get("sizes"):
                await show(c, (f"<b>{escape(g['name'])}</b>\n\nQaysi o'lcham narxi o'zgaradi?",
                               kb(*([b(f"{x['name']}: {som(x['price'])}", f"p:{v}:{i}")] for i, x in enumerate(g["sizes"])), [b("‹ Orqaga", f"g:{v}")])))
            else:
                await ask(bot, chat, uid, {"do": "price", "id": v}, f"<b>{escape(g['name'])}</b>: hozir {som(g['price'])}.\nYangi narxni yozing, masalan 185000")
        elif act == "p":
            gid, i = v.split(":")
            x = find(core.shop(), gid)["sizes"][int(i)]
            await ask(bot, chat, uid, {"do": "price", "id": gid, "size": x["id"]}, f"<b>{escape(x['name'])}</b>: hozir {som(x['price'])}.\nYangi narxni yozing, masalan 185000")
        elif act == "pic":
            await ask(bot, chat, uid, {"do": "pic", "id": v}, f"<b>{escape(find(core.shop(), v)['name'])}</b> uchun yangi suratni yuboring.")
        elif act == "del":
            await show(c, (f"<b>{escape(find(core.shop(), v)['name'])}</b> butunlay o'chirilsinmi?\n\nVaqtincha yo'q bo'lsa, «Tugadi» ni bosgan ma'qul.",
                           kb([b("Ha, o'chirish", f"gone:{v}"), b("Yo'q", f"g:{v}")])))
        elif act == "gone":
            delete_good(v)
            told = "O'chirildi"
            await show(c, view_goods())
        elif act == "add":
            cats = [x for x in core.shop()["cats"] if x["id"] != "all"]
            await show(c, ("<b>➕ Yangi tort</b>\n\nQaysi bo'limga qo'shamiz?", kb(*([b(x["name"], f"cat:{x['id']}")] for x in cats), HOME)))
        elif act == "cat":
            await ask(bot, chat, uid, {"do": "new", "cat": v}, "1/3. Tort suratini yuboring.")
        elif act == "days":
            await show(c, view_days())
        elif act == "day":
            set_day(v, {"open": "pickup", "pickup": "closed", "closed": "open"}[day_state(core.shop(), v)])
            await show(c, view_days())
        elif act == "pause":
            save_settings({"paused": not core.shop().get("paused")})
            told = "To'xtatildi. Mijozlar buyurtma bera olmaydi." if core.shop()["paused"] else "Buyurtma qabul qilish yoqildi."
            await show(c, view_home(private))
        elif act == "rep":
            await show(c, view_report(int(v)))
        elif act == "sheet":
            await send_sheet(bot, chat, int(v))
    except Bad as e:
        await c.answer(str(e), show_alert=True)
        return
    await c.answer(told)


class Waited(BaseFilter):
    async def __call__(self, m: Message) -> bool:
        w = m.from_user and waiting.get(m.from_user.id)
        return bool(w) and w["chat"] == m.chat.id and not (m.text or "").startswith("/")


async def take_photo(m: Message, bot: Bot) -> str:
    if not m.photo:
        raise Bad("Suratni oddiy rasm qilib yuboring (fayl qilib emas).")
    fits = [p for p in m.photo if p.width <= 1300 and (p.file_size or 0) < 690_000] or m.photo[:1]
    return add_photo((await bot.download(fits[-1])).read())


@router.message(Waited(), Owner())
async def answer(m: Message, bot: Bot) -> None:
    """Egasi so'ralgan narsani yubordi: narx, surat yoki yangi tort bosqichlari."""
    uid, w = m.from_user.id, waiting[m.from_user.id]
    try:
        if w["do"] == "price":
            n, s = to_price(m.text), core.shop()
            g = find(s, w["id"])
            x = next((x for x in g["sizes"] if x["id"] == w["size"]), None) if "size" in w and g.get("sizes") else g
            if x is None or x is g and g.get("sizes"):
                raise Bad("Bu o'lcham endi yo'q. /admin dan qaytadan tanlang.")
            x["price"] = n
            save(s)
            gid, head = w["id"], f"✅ Yangi narx: {som(n)}. Do'konda darhol ko'rinadi.\n\n"
        elif w["do"] == "pic":
            pid, s = await take_photo(m, bot), core.shop()
            g = find(s, w["id"])
            g["photo"] = pid
            g.pop("photo2", None)
            save(s)
            clean_photos(s)
            gid, head = w["id"], "✅ Surat almashdi.\n\n"
        elif "pic" not in w:
            w["pic"] = await take_photo(m, bot)
            await ask(bot, m.chat.id, uid, w, "2/3. Tort nomini yozing. Masalan: Napoleon")
            return
        elif "name" not in w:
            w["name"] = text({"n": m.text}, "n", 60, "Nomini matn qilib yozing.")
            await ask(bot, m.chat.id, uid, w, f"3/3. «{escape(w['name'])}» narxini so'mda yozing. Masalan: 250000")
            return
        else:
            n, s = to_price(m.text), core.shop()
            g = new_good(s)
            g.update(name=w["name"], name_ru="", about="", about_ru="", inside="", inside_ru="", cat=w["cat"], vip=w["cat"] == "vip", price=n, photo=w["pic"], off=False)
            save(s)
            gid, head = g["id"], "✅ Tort do'konga qo'shildi. O'lcham, tavsif va kesimini «Qulay panel» da qo'shasiz.\n\n"
    except Bad as e:
        await m.answer(str(e))
        return
    waiting.pop(uid, None)
    v = view_good(gid)
    await m.answer(head + v[0], reply_markup=v[1])


# ---------- zaxira: server qayta yonsa ham narx, tort va buyurtmalar yo'qolmasin ----------
# Bepul serverda disk o'chib turadi. Shuning uchun baza nusxasi do'kon chatida qadalgan faylda saqlanadi.
BACKUP = "zaxira.db"
ready = False
saved_at = 0


async def restore(bot: Bot) -> None:
    """Baza bo'sh bo'lsa, do'kon chatidagi qadalgan nusxadan tiklaydi."""
    global ready, saved_at
    if core.ADMIN and not kv("shop") and not query("SELECT 1 FROM orders LIMIT 1"):
        for wait in (0, 2, 5):
            await asyncio.sleep(wait)
            try:
                pin = (await bot.get_chat(int(core.ADMIN))).pinned_message
                if pin and pin.from_user and pin.from_user.id == bot.id and getattr(pin, "document", None) and pin.document.file_name == BACKUP:
                    load((await bot.download(pin.document)).read())
                    kv("backup", json.dumps([core.ADMIN, pin.message_id]))
                    log.info("zaxiradan tiklandi: %d ta buyurtma", len(query("SELECT id FROM orders")))
                else:
                    log.info("zaxira topilmadi, bo'sh bazadan boshlanadi")
                break
            except Exception:
                log.exception("zaxiradan tiklab bo'lmadi")
    saved_at, ready = core.changes, True


def load(raw: bytes) -> None:
    src = sqlite3.connect(":memory:")
    try:
        src.deserialize(raw)
        if src.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("zaxira buzilgan")
        dst = sqlite3.connect(core.DB_PATH)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def dump() -> bytes:
    con = core.db()
    try:
        return con.serialize()
    finally:
        con.close()


async def backup(bot: Bot) -> None:
    global saved_at
    if not ready or not core.ADMIN or core.changes == saved_at:
        return
    mark, chat = core.changes, int(core.ADMIN)
    raw = dump()
    if len(raw) > 19_000_000:      # Telegram botga 20 MB dan katta faylni qaytarib bermaydi
        log.error("zaxira juda katta: %d MB. Doimiy disk kerak (DB_PATH).", len(raw) // 1_000_000)
        saved_at = mark
        return
    words = (f"💾 Do'kon zaxirasi, {core.now():%d.%m.%Y %H:%M}\nNarxlar, tortlar va buyurtmalar shu faylda. O'chirmang va qadog'ini yechmang: "
             "server qayta yonsa, bot shundan tiklanadi. Ichida mijozlar telefoni bor, boshqaga yubormang.")
    old = json.loads(kv("backup") or "null")
    if old and old[0] == core.ADMIN:
        try:
            await bot.edit_message_media(InputMediaDocument(media=BufferedInputFile(raw, BACKUP), caption=words), chat_id=chat, message_id=old[1])
            saved_at = mark
            return
        except TelegramBadRequest as e:
            log.warning("zaxira xabari yangilanmadi, yangisi yuboriladi: %s", e)
    msg = await bot.send_document(chat, BufferedInputFile(raw, BACKUP), caption=words, disable_notification=True)
    try:
        await bot.pin_chat_message(chat, msg.message_id, disable_notification=True)
    except Exception:
        log.warning("zaxira qadalmadi", exc_info=True)
        await bot.send_message(chat, "⚠️ Zaxira faylini qadab bo'lmadi. Guruhda botni administrator qilib, «Xabarlarni qadash» huquqini bering. "
                                     "Bungacha server qayta yonsa, narxlardagi o'zgarish yo'qoladi.")
    kv("backup", json.dumps([core.ADMIN, msg.message_id]))
    saved_at = mark                # «backup» yozuvining o'zi keyingi nusxaga tushadi


# ---------- eslatmalar ----------
async def remind(bot: Bot) -> None:
    """15 daqiqa javobsiz qolgan buyurtma va ertalabki ro'yxat. Faqat 8:00 dan 22:00 gacha."""
    n = core.now()
    if not core.ADMIN or not 8 <= n.hour < 22:
        return
    old = (n - timedelta(minutes=15)).isoformat()
    for r in query("SELECT id, msg FROM orders WHERE status='new' AND reminded=0 AND created<?", old):
        query("UPDATE orders SET reminded=1 WHERE id=?", r["id"])
        await bot.send_message(int(core.ADMIN), f"⏰ №{r['id']} buyurtma hali javobsiz. Mijoz kutyapti.",
                               reply_markup=kb([b("Buyurtmani ochish", f"order:{r['id']}")]))
    if n.hour < 12 and kv("morning") != n.date().isoformat():
        kv("morning", n.date().isoformat())
        if due(n.date()):
            v = view_list("0")
            await bot.send_message(int(core.ADMIN), "☀️ Xayrli tong!\n\n" + v[0], reply_markup=v[1])


async def helper(app: web.Application):
    bot: Bot = app["bot"]

    async def loop() -> None:
        while True:
            await asyncio.sleep(10)
            for job in (backup, remind):
                try:
                    if ready:
                        await job(bot)
                except Exception:
                    log.exception("fon ishi o'tmadi: %s", job.__name__)

    task = asyncio.create_task(loop())
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    with suppress(Exception):       # server o'chishidan oldin oxirgi o'zgarishlar ham saqlansin
        await asyncio.wait_for(backup(bot), 15)
    with suppress(Exception):
        await bot.session.close()
