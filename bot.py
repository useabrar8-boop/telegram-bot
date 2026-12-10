"""Downloader bot — YouTube + 1000+ sites via yt-dlp.

Setup (no secrets in this file):
  BOT_TOKEN from environment only. Never paste a token here or in chat.
  OWNER_ID optional, for download notifications.

Run:  pip install -r requirements.txt
       BOT_TOKEN=... python bot.py
"""
import os
import re
import asyncio
import urllib.request
import uuid
from datetime import datetime

import requests
import yt_dlp

# Railway's builder does not install system ffmpeg, and merging
# bestvideo+bestaudio needs it — so ffmpeg comes bundled via pip.
try:
    import imageio_ffmpeg
    FFMPEG_PATH = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FFMPEG_PATH = None
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, MessageHandler, filters, ContextTypes,
    CallbackQueryHandler, CommandHandler,
)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
OWNER_ID = int(os.environ.get("OWNER_ID", "5483673756") or 5483673756)

QUALITY_LABELS = {
    "360": "৩৬০p ভিডিও",
    "720": "৭২০p ভিডিও",
    "1080": "১০৮০p ভিডিও",
    "best": "সেরা মানের ভিডিও",
    "audio": "অডিও",
}

QUALITY_FORMATS = {
    "360": "bestvideo[height<=360]+bestaudio/best[height<=360]/best",
    "720": "bestvideo[height<=720]+bestaudio/best[height<=720]/best",
    "1080": "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
    "best": "bestvideo+bestaudio/best",
}

# Telegram Bot API file limit is 50 MB. Warn before a long download.
MAX_MB = 49
os.makedirs("downloads", exist_ok=True)

# callback_data is limited to 64 bytes, so URLs live here under a short id.
PENDING = {}
PENDING_TITLE = {}

SHORT_DOMAINS = ["vt.tiktok.com", "vm.tiktok.com", "pin.it", "t.co", "bit.ly", "youtu.be"]


def expand_url(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.url
    except Exception:
        return url


def normalise_url(url):
    if any(d in url for d in SHORT_DOMAINS):
        return expand_url(url)
    return url


def get_ydl_base():
    opts = {
        "quiet": True,
        "noplaylist": True,
        "http_headers": {
            "User-Agent": "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 Chrome/112.0.0.0 Mobile Safari/537.36",
        },
    }
    if FFMPEG_PATH:
        opts["ffmpeg_location"] = FFMPEG_PATH
    # YouTube blocks datacenter IPs (Railway/Render) on its web client
    # with HTTP 403 — ask as the Android/iOS apps first, web last.
    # A client that works today can break tomorrow, so this is a
    # preference list, not a single pinned client.
    opts["extractor_args"] = {
        "youtube": ["player_client=android,ios,web"],
    }
    return opts


def get_video_info(url):
    """Title + size estimate, no download. Works for YouTube, Facebook,
    Instagram, TikTok, X, Pinterest and every other yt-dlp site."""
    url = normalise_url(url)
    ydl_opts = get_ydl_base()
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)
        return {
            "title": info.get("title") or "ভিডিও",
            "url": info.get("webpage_url") or url,
            "duration": info.get("duration"),
            "filesize": info.get("filesize") or info.get("filesize_approx"),
        }


def upload_to_gofile(file_path):
    """Big files (>50 MB, Telegram's bot limit) go to GoFile instead:
    free, no published per-file size cap, no account needed — a guest
    account is created on upload. The link stays alive as long as it is
    downloaded at least once every 10 days (GoFile's inactivity rule)."""
    with open(file_path, "rb") as f:
        resp = requests.post(
            "https://upload.gofile.io/uploadfile",
            files={"file": (os.path.basename(file_path), f)},
            timeout=1800,
        )
    resp.raise_for_status()
    data = resp.json().get("data", {})
    link = data.get("downloadPage")
    if not link:
        raise Exception(f"GoFile লিংক পাওয়া যায়নি: {resp.text[:200]}")
    return link


def download_media(url, quality):
    url = normalise_url(url)
    base = get_ydl_base()
    if quality == "audio":
        opts = {
            **base,
            "format": "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best",
            "outtmpl": "downloads/%(title)s.%(ext)s",
            "restrictfilenames": True,
        }
    else:
        opts = {
            **base,
            # chosen quality: best video up to that height + best audio, merged to mp4
            "format": QUALITY_FORMATS.get(quality, QUALITY_FORMATS["best"]),
            "merge_output_format": "mp4",
            "outtmpl": "downloads/%(title)s.%(ext)s",
            "restrictfilenames": True,
        }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        return ydl.prepare_filename(info)


async def notify_owner(bot, user, url, quality, title):
    try:
        username = f"@{user.username}" if user.username else "নেই"
        time_now = datetime.now().strftime("%d %b %Y, %I:%M %p")
        text = (
            "📥 নতুন ডাউনলোড!\n"
            "━━━━━━━━━━━━━━\n"
            f"👤 নাম: {user.first_name}\n"
            f"🆔 ID: {user.id}\n"
            f"📛 Username: {username}\n"
            f"🎬 কী ডাউনলোড করলো: {title}\n"
            f"🎯 কোয়ালিটি: {quality}\n"
            f"🔗 লিংক: {url}\n"
            f"🕐 সময়: {time_now}"
        )
        await bot.send_message(chat_id=OWNER_ID, text=text)
    except Exception:
        pass


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 স্বাগতম!\n\n"
        "যেকোনো ভিডিও লিংক পাঠান — YouTube, Facebook, Instagram, "
        "TikTok, X, Pinterest সহ ১০০০+ সাইট থেকে ডাউনলোড হবে।\n\n"
        "📌 লিংক পাঠালেই কোয়ালিটি বেছে নিন — ৩৬০p, ৭২০p, ১০৮০p, সেরা মান, বা শুধু অডিও।\n"
        "⚠️ ৫০ MB-র বেশি বড় ভিডিও হলে ফাইলের বদলে ডাউনলোড লিংক দেওয়া হবে — যত বড়ই হোক।"
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    text = message.text.strip()
    if not re.match(r"^https?://", text):
        await message.reply_text(
            "👋 স্বাগতম!\n\nযেকোনো ভিডিও লিংক পাঠান।\n\n"
            "✅ YouTube, Facebook, TikTok, Instagram, X, Pinterest সহ ১০০০+ সাইট সাপোর্টেড।"
        )
        return
    url_id = uuid.uuid4().hex[:8]
    PENDING[url_id] = text
    await show_menu(message, url_id)


async def show_menu(message, url_id):
    url = PENDING.get(url_id)
    if not url:
        await message.reply_text("❌ লিংকটা আর নেই, আবার পাঠান।")
        return
    status = await message.reply_text("⏳ লিংক প্রসেস হচ্ছে...")
    try:
        loop = asyncio.get_running_loop()
        info = await loop.run_in_executor(None, get_video_info, url)
        await status.delete()
        title = info["title"]
        PENDING_TITLE[url_id] = title
        size = info.get("filesize")
        size_note = ""
        if size and size > MAX_MB * 1024 * 1024:
            size_note = "\n\n⚠️ ভিডিওটা ৫০ MB-র বেশি হতে পারে — তখন ফাইল না পাঠিয়ে ডাউনলোড লিংক দেওয়া হবে।"
        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🎬 ৩৬০p", callback_data=f"dl|360|{url_id}"),
                InlineKeyboardButton("🎬 ৭২০p", callback_data=f"dl|720|{url_id}"),
            ],
            [
                InlineKeyboardButton("🎬 ১০৮০p", callback_data=f"dl|1080|{url_id}"),
                InlineKeyboardButton("🎬 সেরা মান", callback_data=f"dl|best|{url_id}"),
            ],
            [InlineKeyboardButton("🎵 শুধু অডিও", callback_data=f"dl|audio|{url_id}")],
        ])
        await message.reply_text(
            f"🎬 {title}{size_note}\n\n👇 কোন কোয়ালিটি চান?",
            reply_markup=keyboard,
        )
    except Exception as e:
        await status.edit_text(f"❌ লিংক প্রসেস করা যায়নি:\n{e}")


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user
    data = query.data

    if data.startswith("dl|"):
        _, quality, url_id = data.split("|", 2)
        url = PENDING.get(url_id)
        if not url:
            await query.answer("❌ লিংকটা আর নেই, আবার পাঠান।", show_alert=True)
            return
        q_name = QUALITY_LABELS.get(quality, quality)
        title = PENDING_TITLE.get(url_id, "ভিডিও")
        await query.answer(f"⬇️ {q_name} ডাউনলোড শুরু হচ্ছে...")
        await query.message.edit_text(f"📥 {q_name} ডাউনলোড হচ্ছে... অনুগ্রহ করে অপেক্ষা করুন।")
        try:
            loop = asyncio.get_running_loop()
            file_path = await loop.run_in_executor(None, download_media, url, quality)
            if not file_path or not os.path.exists(file_path):
                raise Exception("ফাইল ডাউনলোড হয়নি।")
            if os.path.getsize(file_path) > MAX_MB * 1024 * 1024:
                # too big for Telegram itself — store it on GoFile and give a link
                size_mb = os.path.getsize(file_path) / (1024 * 1024)
                await query.message.edit_text(
                    f"📤 ফাইলটা {size_mb:.0f} MB — Telegram-এ পাঠানো যাবে না, "
                    "স্টোরেজে তুলছি... লিংক আসছে।"
                )
                link = await loop.run_in_executor(None, upload_to_gofile, file_path)
                os.remove(file_path)
                await query.message.edit_text(
                    f"✅ ভিডিও রেডি! 🎬\n\n"
                    f"🎬 {title}\n"
                    f"📦 সাইজ: {size_mb:.0f} MB\n"
                    f"🔗 ডাউনলোড লিংক: {link}\n\n"
                    "⚠️ লিংকটা ১০ দিনের মধ্যে একবার নামিয়ে নিন — "
                    "১০ দিন কেউ না নামালে লিংকটা মুছে যেতে পারে।"
                )
                await notify_owner(context.bot, user, url, q_name + " (GoFile লিংক)", title)
                return
            await query.message.edit_text("📤 আপলোড হচ্ছে...")
            with open(file_path, "rb") as f:
                if quality == "audio":
                    await query.message.reply_audio(audio=f, caption="✅ অডিও রেডি! 🎵")
                else:
                    await query.message.reply_video(video=f, caption="✅ ভিডিও রেডি! 🎬")
            # owner gets the notification only when the download really reached the user
            await notify_owner(context.bot, user, url, q_name, title)
            if os.path.exists(file_path):
                os.remove(file_path)
            await query.message.delete()
        except Exception as e:
            await query.message.edit_text(f"❌ সমস্যা হয়েছে:\n{e}")


def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN environment variable নেই — BotFather-এর টোকেন env-এ বসান, ফাইলে নয়।")
    app = (
        Application.builder().token(BOT_TOKEN)
        .read_timeout(300).write_timeout(300)
        .connect_timeout(300).pool_timeout(300).build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(handle_callback))
    print("🤖 বট চালু হয়েছে!")
    app.run_polling()


if __name__ == "__main__":
    main()
