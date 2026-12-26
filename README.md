# Shirinlik do'koni: Telegram bot + mini app

Bitta Python dastur: botni ham, uning ichida ochiladigan do'konni ham ishlatadi.

| Fayl | Nima uchun |
|---|---|
| `main.py` | bot, buyurtma qabul qilish, holat tugmalari |
| `admin.py`, `web/admin.html` | egasi uchun boshqaruv: botdagi `/admin` va saytdagi panel, zaxira, eslatma |
| `products.json` | brend, mahsulot, porsiya, narx, filiallar, yetkazish, bayram banneri |
| `web/index.html` | mini app ko'rinishi |
| `web/lib/` | xarita kutubxonasi (Leaflet) |
| `web/img/` | suratlar: har mahsulotga ikkita, `chocoa.webp` va `chocob.webp` kabi |

## 1. Bot ochish
1. Telegramda **@BotFather** ga `/newbot` yozing, nom va username tanlang.
2. U bergan **token**ni saqlab qo'ying. Token parol kabi: uni hech kimga yubormang.

## 2. Serverga qo'yish (Render, bepul reja)
1. Papkani GitHub'ga yuklang (`.env` faylisiz).
2. `https://render.com/deploy?repo=GITHUB_MANZILINGIZ` havolasini oching va GitHub orqali kiring.
   Repo yopiq bo'lsa: Render'da **New → Blueprint** ni bosib, repongizni tanlang.
3. `BOT_TOKEN` ga BotFather bergan tokenni, `ADMIN_CHAT_ID` ga hozircha `0` yozing va tasdiqlang.
   Qolgan sozlamalar `render.yaml` da tayyor.

## 3. Buyurtmalar qayerga kelishi
1. Botga `/id` yozing (yoki botni xodimlar guruhiga qo'shib, o'sha yerda yozing).
2. Chiqqan raqamni Render'dagi **Environment** bo'limida `ADMIN_CHAT_ID` ga `0` o'rniga yozing.
3. Dastur qayta ishga tushgach, sinov buyurtmasi bering.

Bu qilinmaguncha mini app buyurtma qabul qilmaydi va buni mijozga aytadi.

## Buyruqlar
- `/start`: bosh menyu: bot nima qila olishi va tugmalar
- `/yordam`: qanday buyurtma beriladi
- `/til`: tilni o'zgartirish
- `/buyurtmalar`: mijozning oxirgi 5 ta buyurtmasi
- `/id`: chat raqami
- `/admin`: do'konni boshqarish (faqat egasi)
- `/bugun`: bugun topshiriladigan buyurtmalar (faqat do'kon chatida)

Mijoz birinchi `/start` da telefon raqamini tugma orqali tasdiqlaydi, keyin xohlasa joylashuvini yuboradi.
Tasdiqlanmagan raqam bilan buyurtma qabul qilinmaydi. Mijoz ma'lumotini menyudagi «Ma'lumotlarim» dan o'chira oladi.

Mijoz botga savol yozsa, u do'kon chatiga tushadi. Javob berish uchun `#u...` yozuvli xabarga Reply qiling.

Buyurtma ostidagi tugmalarni (Qabul qilindi, Tayyor, Yo'lda, Topshirildi, Rad etildi) bossangiz, mijozga xabar boradi.
Guruhda shu tugmalarni guruhdagi har kim bosa oladi.

START bosilishidan oldin ko'rinadigan tavsif va buyruqlar ro'yxati `main.py` dagi `ABOUT`, `SHORT`, `COMMANDS` dan olinadi.
Server ishga tushganda ularni Telegramga o'zi yuboradi, BotFather'da yozish shart emas.

## Boshqaruv paneli
Botga `/admin` yozing. Botning o'zida buyurtma, narx, surat, «tugadi», yopiq kun va hisobot bor.
«Qulay panelni ochish» tugmasi saytdagi to'liq panelni ochadi (`/admin` sahifasi, faqat Telegram ichida).

- Kim kira oladi: `ADMIN_CHAT_ID` dagi odam. U guruh bo'lsa, guruh administratorlari. Yana odam qo'shish: `ADMIN_IDS` ga raqamlarini vergul bilan yozing.
- 15 daqiqa javobsiz qolgan buyurtma va ertalab bugungi ro'yxat do'kon chatiga eslatiladi (8:00 dan 22:00 gacha).
- **Zaxira:** narx, tort va buyurtmalar `zaxira.db` fayli bo'lib do'kon chatiga qadaladi va o'zi yangilanadi. Server bo'sh baza bilan yonsa, bot shundan tiklanadi.
  Faylni o'chirmang, qadog'ini yechmang va ustidan boshqa xabar qadamang. Ichida mijozlar telefoni bor. Guruhda botga «Xabarlarni qadash» huquqini bering.
- Panelda biror narsa saqlangach, ma'lumot bazadan olinadi va `products.json` dagi keyingi o'zgarishlar ko'rinmaydi.

## Narx yoki mahsulotni faylda o'zgartirish
`products.json` ni tahrirlang va GitHub'ga yuklang. Narxni server shu fayldan oladi, mijoz uni o'zgartira olmaydi.

| Nima | `products.json` da qayerda |
|---|---|
| Porsiya va narxi | mahsulot ichida `sizes`. Bitta narx bo'lsa, `sizes` o'rniga `price` |
| Nachinka tanlash | `fills` |
| Tortga yozuv | `"text": true` |
| Ruscha matn | nomi `_ru` bilan tugaydigan maydonlar. Kirillcha o'zi chiqadi |
| Filiallar | `branches`: manzil, `lat`/`lng` nuqta, ish vaqti, telefon |
| Yetkazish | `delivery`: `free_km` gacha bepul, keyin har km `per_km` so'm, eng uzog'i `max_km` |
| Bepul hudud | `delivery.zones`: `points` chegara nuqtalari `[lat, lng]`. Ichida bepul, tashqarida har km `per_km`. `zones` bo'sh bo'lsa, `free_km` ishlaydi |
| Kun bo'yi yetkazish | `delivery.all_day`: shu kunlari soat so'ralmaydi |
| Bayram kunlari | `holiday`: `until` gacha faqat `pickup` va `delivery` dagi kunlar ochiq |
| Qo'shimcha raqam majburiymi | `phone2_required`: `true` yoki `false` |
| VIP mahsulot | mahsulotda `"vip": true`, bo'limi `"cat": "vip"` |
| Ichida nima bor | `inside`, `inside_ru` |
| Tort kesimi rasmi | `layers`: tepadan pastga qatlamlar. `t` turi: `biskvit`, `qizil`, `shoko`, `krem`, `oqkrem`, `kakao`, `malina`, `qulupnay`, `banan`, `glazur` |
| Yetkazish yo'q kunlar | `delivery.off_dates`: `["2026-12-28"]` |
| Dam olish kunlari | `closed_dates` |
| Bayram banneri | `season`. `until` kuni o'zi yo'qoladi |

Masofa eng yaqin filialdan to'g'ri chiziq bo'yicha hisoblanadi, yo'l bo'yicha emas.

**Hozirgi filiallar, manzillar, telefonlar, porsiya narxlari va nachinkalar namuna. Ishga tushirishdan oldin o'zingiznikini yozing.**

Yangi mahsulot `id` si `napoleon` bo'lsa, suratlari `web/img/napoleona.webp` va `web/img/napoleonb.webp` bo'ladi.

## Bilib qo'ying
- Bepul Render 15 daqiqa murojaat bo'lmasa uxlaydi. Bot uxlamasligi uchun har 10 daqiqada o'z `/health` manziliga so'rov yuboradi (`PING_MINUTES=0` o'chiradi).
- Render oyiga 750 bepul soat beradi. Uxlamaydigan bitta bot 744 soatgacha oladi, shuning uchun shu akkauntda ikkinchi bepul xizmat ishlasa, soat yetmaydi va oy oxirigacha hammasi to'xtaydi.
- Bepul rejada `orders.db` qayta ishga tushganda o'chadi, bot uni chatdagi zaxiradan tiklaydi. Oxirgi bir necha soniyadagi o'zgarish yo'qolishi mumkin.
  Haqiqiy savdo uchun doimiy diskli pullik reja oling va `DB_PATH` ga diskdagi yo'lni yozing.
- Onlayn to'lov `PAYMENT_TOKEN` yozilmaguncha ko'rinmaydi, naqd va karta (olganda) ishlayveradi.
  Tokenni olish: @BotFather → `/mybots` → bot → **Payments** → ro'yxatdagi Click yoki Payme. Avval ular bilan shartnoma kerak.
- Onlayn buyurtma do'konga pul to'langach boradi. 30 daqiqada to'lanmasa, bekor bo'ladi.
- Onlayn to'lovni yoqsangiz, doimiy disk (`DB_PATH`) ham qo'ying: to'lov paytida server qayta ishga tushsa, buyurtma tarkibi yo'qoladi.
- Rad etilgan buyurtmaning pulini bot qaytarmaydi, Click yoki Payme kabinetidan o'zingiz qaytarasiz.
- Xarita OpenStreetMap'ning bepul serveridan ochiladi. Mijoz juda ko'paysa, pullik xarita xizmatiga o'ting.

## Kompyuterda ishlatish
```
pip install -r requirements.txt
cp .env.example .env      # Windows: copy .env.example .env
python main.py
```
`BOT_TOKEN` ni `.env` ga yozing. `WEBAPP_URL` bo'sh bo'lsa, bot ishlaydi, lekin mini app tugmasi chiqmaydi.
Do'konni brauzerda http://localhost:8080 da ko'rasiz, buyurtma esa faqat Telegram ichida yuboriladi.
Server va kompyuterda bir xil token bilan bir vaqtda ishlatmang.
