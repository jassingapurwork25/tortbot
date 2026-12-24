# Shirinlik do'koni: Telegram bot + mini app

Bitta Python dastur: botni ham, uning ichida ochiladigan do'konni ham ishlatadi.

| Fayl | Nima uchun |
|---|---|
| `main.py` | bot, buyurtma qabul qilish, holat tugmalari |
| `products.json` | brend nomi, mahsulotlar, narxlar, yetkazish haqi, soatlar |
| `web/index.html` | mini app ko'rinishi |
| `web/img/` | suratlar: har mahsulotga ikkita, `halqaa.webp` va `halqab.webp` kabi |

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
- `/start`: do'konni ochish
- `/buyurtmalar`: mijozning oxirgi 5 ta buyurtmasi
- `/id`: chat raqami
- `/bugun`: bugun topshiriladigan buyurtmalar (faqat do'kon chatida)

Buyurtma ostidagi tugmalarni (Qabul qilindi, Tayyor, Yo'lda, Rad etildi) bossangiz, mijozga xabar boradi.
Guruhda shu tugmalarni guruhdagi har kim bosa oladi.

## Narx yoki mahsulotni o'zgartirish
`products.json` ni tahrirlang va GitHub'ga yuklang. Narxni server shu fayldan oladi, mijoz uni o'zgartira olmaydi.
Yangi mahsulot `id` si `napoleon` bo'lsa, suratlari `web/img/napoleona.webp` va `web/img/napoleonb.webp` bo'ladi.

## Bilib qo'ying
- Bepul Render 15 daqiqa murojaat bo'lmasa uxlaydi, keyingi ochilish bir daqiqagacha cho'ziladi.
- Bepul rejada `orders.db` qayta ishga tushganda o'chadi, ya'ni `/buyurtmalar` va `/bugun` ro'yxati tozalanadi.
  Buyurtmalar do'kon chatida qoladi va tugmalar ishlayveradi. Haqiqiy savdo uchun doimiy diskli pullik reja oling
  va `DB_PATH` ga diskdagi yo'lni yozing.
- To'lov yo'q: pul topshirishda olinadi. Click yoki Payme alohida ulanadi.

## Kompyuterda ishlatish
```
pip install -r requirements.txt
cp .env.example .env      # Windows: copy .env.example .env
python main.py
```
`BOT_TOKEN` ni `.env` ga yozing. `WEBAPP_URL` bo'sh bo'lsa, bot ishlaydi, lekin mini app tugmasi chiqmaydi.
Do'konni brauzerda http://localhost:8080 da ko'rasiz, buyurtma esa faqat Telegram ichida yuboriladi.
Server va kompyuterda bir xil token bilan bir vaqtda ishlatmang.
