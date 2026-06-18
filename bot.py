import os
import json
import base64
import logging
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, MessageHandler, CommandHandler, ContextTypes, filters
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from anthropic import Anthropic

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
CHANNEL_ID = os.getenv("CHANNEL_ID")  # masalan: @mening_kanalim yoki -100123456789
ADMIN_ID = int(os.getenv("ADMIN_ID"))
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
POST_TIMES = os.getenv("POST_TIMES", "09:00,19:00").split(",")  # "HH:MM,HH:MM"

QUEUE_FILE = Path("queue.json")
client = Anthropic(api_key=ANTHROPIC_API_KEY)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


def load_queue():
    if QUEUE_FILE.exists():
        return json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
    return []


def save_queue(queue):
    QUEUE_FILE.write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")


async def generate_caption(image_b64, media_type, user_text):
    """Claude orqali post matni (caption) generatsiya qilish."""
    content = []
    if image_b64:
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": "image/jpeg", "data": image_b64},
        })

    prompt = (
        "Sen Telegram kanali uchun chiroyli, qiziqarli postlar yozadigan kontent yaratuvchisan. "
        f"Media turi: {media_type}. "
    )
    if user_text:
        prompt += f"Foydalanuvchi qo'shgan izoh: {user_text}. "
    prompt += (
        "Shu asosida o'zbek tilida, 2-4 jumladan iborat, jonli va qiziqarli post matni yoz. "
        "Oxirida 3-5 ta mos hashtag qo'sh. Faqat tayyor matnni qaytar, boshqa hech narsa yozma."
    )
    content.append({"type": "text", "text": prompt})

    message = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=300,
        messages=[{"role": "user", "content": content}],
    )
    return message.content[0].text.strip()


async def download_b64(file_id, context: ContextTypes.DEFAULT_TYPE):
    try:
        file = await context.bot.get_file(file_id)
        data = await file.download_as_bytearray()
        return base64.b64encode(bytes(data)).decode()
    except Exception as e:
        logger.warning(f"Rasm yuklab olishda xato: {e}")
        return None


async def handle_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    msg = update.message
    user_text = msg.caption

    file_id = None
    media_type = None
    thumb_b64 = None

    if msg.photo:
        file_id = msg.photo[-1].file_id
        media_type = "photo"
        thumb_b64 = await download_b64(file_id, context)
    elif msg.video:
        file_id = msg.video.file_id
        media_type = "video"
        if msg.video.thumbnail:
            thumb_b64 = await download_b64(msg.video.thumbnail.file_id, context)
    elif msg.audio:
        file_id = msg.audio.file_id
        media_type = "audio"
        if msg.audio.thumbnail:
            thumb_b64 = await download_b64(msg.audio.thumbnail.file_id, context)
    else:
        await msg.reply_text("Faqat rasm, video yoki audio yuboring 🙂")
        return

    status = await msg.reply_text("⏳ AI post matnini tayyorlayapti...")

    try:
        caption = await generate_caption(thumb_b64, media_type, user_text)
    except Exception as e:
        logger.error(f"AI xatosi: {e}")
        caption = user_text or "Yangi post 📌"

    queue = load_queue()
    queue.append({
        "type": media_type,
        "file_id": file_id,
        "caption": caption,
        "added_at": datetime.now().isoformat(),
    })
    save_queue(queue)

    await status.edit_text(
        f"✅ Navbatga qo'shildi (jami: {len(queue)})\n\n"
        f"Tayyor matn:\n{caption}\n\n"
        f"/post_now — hoziroq joylash\n/queue — navbatni ko'rish"
    )


async def publish_item(item, bot):
    if item["type"] == "photo":
        await bot.send_photo(CHANNEL_ID, item["file_id"], caption=item["caption"])
    elif item["type"] == "video":
        await bot.send_video(CHANNEL_ID, item["file_id"], caption=item["caption"])
    elif item["type"] == "audio":
        await bot.send_audio(CHANNEL_ID, item["file_id"], caption=item["caption"])


async def post_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    queue = load_queue()
    if not queue:
        await update.message.reply_text("Navbat bo'sh.")
        return
    item = queue.pop(0)
    await publish_item(item, context.bot)
    save_queue(queue)
    await update.message.reply_text(f"✅ Kanalga joylandi. Navbatda qoldi: {len(queue)}")


async def show_queue(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    queue = load_queue()
    if not queue:
        await update.message.reply_text("Navbat bo'sh.")
        return
    lines = [f"{i+1}. [{item['type']}] {item['caption'][:60]}..." for i, item in enumerate(queue)]
    await update.message.reply_text(f"📋 Navbatda {len(queue)} ta post:\n\n" + "\n\n".join(lines))


async def scheduled_post(bot):
    queue = load_queue()
    if not queue:
        logger.info("Avtomatik joylash: navbat bo'sh, o'tkazib yuborildi.")
        return
    item = queue.pop(0)
    await publish_item(item, bot)
    save_queue(queue)
    logger.info("Avtomatik post kanalga joylandi.")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Salom! Menga rasm, video yoki audio yuboring — men AI yordamida chiroyli post matni yozaman "
        "va navbatga qo'yaman.\n\n"
        "/post_now — navbatdagi birinchi postni hoziroq joylash\n"
        "/queue — navbatni ko'rish\n\n"
        f"Avtomatik joylash vaqtlari: {', '.join(POST_TIMES)}"
    )


def main():
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("post_now", post_now))
    app.add_handler(CommandHandler("queue", show_queue))
    app.add_handler(MessageHandler(filters.PHOTO | filters.VIDEO | filters.AUDIO, handle_media))

    scheduler = AsyncIOScheduler()
    for t in POST_TIMES:
        hour, minute = map(int, t.strip().split(":"))
        scheduler.add_job(
            lambda: app.create_task(scheduled_post(app.bot)),
            "cron",
            hour=hour,
            minute=minute,
        )
    scheduler.start()

    logger.info("Bot ishga tushdi.")
    app.run_polling()


if __name__ == "__main__":
    main()
