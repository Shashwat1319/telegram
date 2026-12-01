import os, random, logging, asyncio, argparse, time
from datetime import datetime, timezone
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, Bot
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ChatJoinRequestHandler, ContextTypes
from telegram.error import BadRequest
from config_loader import load_config
from utils import esc_md, render_md, tracked_url, load_content_items
from data import load_json, save_json

load_dotenv()
log = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is required")
config = load_config()
bot_cfg = config.get("bot", {})
BOT_USERNAME = bot_cfg.get("username", os.getenv("BOT_USERNAME", "YourBot"))
CHANNEL_ID = bot_cfg.get("channel_id", os.getenv("CHANNEL_ID", "@channel"))
CHANNEL_HANDLE = bot_cfg.get("channel_handle", "channel")
WELCOME_MSG = bot_cfg.get("welcome_message", "Welcome!")
REFERRAL_REMINDER_MSG = bot_cfg.get("referral_reminder_message", "Invite friends and earn rewards!")
CONTENT_CMD = bot_cfg.get("content_command", "random")
CONTENT_CMD_LABEL = bot_cfg.get("content_command_label", "Get Content")
CONTENT_SOURCE = config.get("content", {}).get("source_file", "content.json")
PREMIUM_CHANNEL = bot_cfg.get("premium_channel_handle", "smartgahrpremium")
PREMIUM_UNLOCK = int(bot_cfg.get("premium_unlock_referrals", 2))
PREMIUM_DURATION_DAYS = int(os.getenv("PREMIUM_DURATION_DAYS", "30"))

_content_cache = {"items": None, "ts": 0.0}

def get_random_item():
    now = time.monotonic()
    if _content_cache["items"] is None or now - _content_cache["ts"] > 60:
        _content_cache["items"] = load_content_items(CONTENT_SOURCE)
        _content_cache["ts"] = now
    items = _content_cache["items"]
    if not items:
        return None
    posted_path = CONTENT_SOURCE.replace(".json", "_posted.json")
    posted = load_json(posted_path, default={})
    unposted = [it for it in items if (it.get("id") or it.get("title")) not in posted]
    return random.choice(unposted if unposted else items)

async def start(update, context):
    user = update.effective_user
    if not user:
        return
    if context.args and context.args[0] == "topdeal":
        msg, kb = build_topdeal_msg()
        if msg:
            await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=kb)
            return
    msg = (
        f"👋 *Welcome {esc_md(user.first_name)}!*\n\n{esc_md(WELCOME_MSG)}\n\n"
        f"📌 *Commands:*\n"
        f"• /{CONTENT_CMD} — {CONTENT_CMD_LABEL}\n"
        f"• /referral — Invite friends & unlock premium\n"
        f"• /topdeal — Best discount deal\n"
        f"• /search <kw> — Search deals\n\n"
        f"🎁 *Refer {PREMIUM_UNLOCK} friends → {PREMIUM_DURATION_DAYS} din FREE Premium* (secret extra deals channel)\n\n"
        f"Join @{esc_md(CHANNEL_HANDLE)} for daily deals! 🚀"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🏆 Top Deal Today", callback_data="show_topdeal")],
        [InlineKeyboardButton("📢 Join Channel", url=f"https://t.me/{CHANNEL_HANDLE}")],
        [InlineKeyboardButton("🎯 Get Referral Link", url=f"https://t.me/{BOT_USERNAME}?start=ref")],
        [InlineKeyboardButton(f"🔥 {CONTENT_CMD_LABEL}", callback_data=CONTENT_CMD)],
    ])
    await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=kb)

async def random_item(update, context):
    if not update.effective_user or not update.message:
        return
    item = get_random_item()
    if not item or not isinstance(item, dict):
        await update.message.reply_text("No content available right now. Check back soon!")
        return
    title = esc_md(str(item.get("title", "Item"))[:60])
    body = render_md(str(item.get("body", ""))[:200])
    link = item.get("link", "")
    image = item.get("image", "")
    tracked = tracked_url(link, title=item.get("title"), price=item.get("price"), discount=item.get("discount"), image=item.get("image")) if link else ""
    msg = f"*{title}*\n\n{body}"
    if tracked:
        msg += f"\n\n👉 [Learn More]({tracked})"
    msg += f"\n\n📢 Join @{esc_md(CHANNEL_HANDLE)} for more!"
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔗 Open", url=tracked or link)],
        [InlineKeyboardButton("📢 Join Channel", url=f"https://t.me/{CHANNEL_HANDLE}")]
    ])
    if image:
        try:
            await update.message.reply_photo(photo=image, caption=msg, parse_mode="Markdown", reply_markup=kb)
            return
        except Exception as e:
            log.debug("Photo send failed, falling back to text: %s", e)
    await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=kb)

_referral_cooldowns = {}
_referral_cooldown_lock = asyncio.Lock()

async def referral(update, context):
    user = update.effective_user
    if not user or not update.message:
        return
    now = time.monotonic()
    wait = 0
    async with _referral_cooldown_lock:
        stale = [uid for uid, t in _referral_cooldowns.items() if now - t >= 30]
        for uid in stale:
            del _referral_cooldowns[uid]
        last = _referral_cooldowns.get(user.id, 0)
        if now - last < 30:
            wait = int(30 - (now - last))
        else:
            _referral_cooldowns[user.id] = now
    if wait:
        await update.message.reply_text(f"⏳ Please wait {wait}s before using /referral again.")
        return
    try:
        from referral import generate_referral_link, get_user_stats, get_premium_status, ensure_premium_expiry, PREMIUM_REFERRALS_NEEDED, PREMIUM_DURATION_DAYS
        link = await generate_referral_link(user.id)
        _, count, points = get_user_stats(user.id)
        active, _, expires = get_premium_status(user.id)
        if count >= PREMIUM_REFERRALS_NEEDED:
            ensure_premium_expiry(user.id)
    except Exception as e:
        log.error("Referral error for user %d: %s", user.id, e)
        await update.message.reply_text("❌ Could not generate referral link right now. Make sure the bot is admin in the channel. Try again later.")
        return
    remaining = max(0, PREMIUM_UNLOCK - count)
    progress_filled = min(count, PREMIUM_UNLOCK)
    progress = "▓" * progress_filled + "░" * max(0, PREMIUM_UNLOCK - progress_filled)
    if count >= PREMIUM_UNLOCK and active:
        exp_line = f"\n⏳ *Expires:* {expires[:10]}\n\nRefer {PREMIUM_UNLOCK} aur friends → *renew* kar ke premium badhao!" if expires else ""
        status_line = (
            f"🎖️ *PREMIUM ACTIVE!*\n\n"
            f"✅ Aapne {count} friends join karwaye hain — {PREMIUM_DURATION_DAYS} din ka FREE Premium active hai!{exp_line}\n\n"
            f"🔓 Secret deals channel: @{esc_md(PREMIUM_CHANNEL)}\n\n"
            f"Renew karo: share karte raho — har {PREMIUM_UNLOCK} naye join pe premium dobara unlock hota hai! 🎁"
        )
    elif count >= PREMIUM_UNLOCK and not active:
        status_line = (
            f"⏰ *PREMIUM EXPIRED*\n\n"
            f"Aapka 30-din premium khatam ho gaya hai. 🥲\n\n"
            f"✅ *Renew karo:* {PREMIUM_UNLOCK} aur naye friends ko join karwao → premium turant {PREMIUM_DURATION_DAYS} din ke liye wapas!\n\n"
            f"🔗 `{link}`\n\n"
            f"`{progress}` {count}/{PREMIUM_UNLOCK} + renew"
        )
    else:
        status_line = (
            f"🎯 *Aapka Referral Link*\n\n"
            f"{PREMIUM_UNLOCK} friends ko invite karo → *{PREMIUM_DURATION_DAYS} din FREE Premium* unlock! 🔓\n"
            f"Premium me milega: secret deals, early access, exclusive discounts.\n\n"
            f"🔗 `{link}`\n\n"
            f"📊 *Progress:*\n"
            f"`{progress}` {count}/{PREMIUM_UNLOCK} friends joined\n\n"
            f"{'🎉 Bas ' + str(remaining) + ' aur friend! Premium unlock karne wale hain aap!' if remaining <= 2 else '👉 Abhi share karo — ' + str(remaining) + ' aur chahiye!'}\n\n"
            f"💡 *Kaise kaam karta hai:*\n"
            f"1. Ye link share karo WhatsApp/Telegram pe\n"
            f"2. Friends is link se channel join karein\n"
            f"3. {PREMIUM_UNLOCK} joins = {PREMIUM_DURATION_DAYS} din FREE premium access"
        )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Join Channel", url=f"https://t.me/{CHANNEL_HANDLE}")],
    ])
    if count >= PREMIUM_UNLOCK:
        kb.inline_keyboard.insert(0, [InlineKeyboardButton("🔓 Premium Deals", url=f"https://t.me/{PREMIUM_CHANNEL}")])
    share_text = f"Roz verified Amazon deals milti hain — 40%25+ off only! SmartGahr join karo %F0%9F%94%A5 t.me/{CHANNEL_HANDLE}"
    kb.inline_keyboard.insert(0, [InlineKeyboardButton("📤 Share with Friends", url=f"https://t.me/share/url?url={link}&text={share_text}")])
    if len(status_line) > 4000:
        status_line = status_line[:4000] + "\n\n⚠️ Some details truncated."
    await update.message.reply_text(status_line, parse_mode="Markdown", reply_markup=kb)

async def premium_cmd(update, context):
    user = update.effective_user
    try:
        from referral import get_premium_status, generate_referral_link, PREMIUM_REFERRALS_NEEDED, PREMIUM_DURATION_DAYS
        active, count, expires = get_premium_status(user.id)
    except Exception as e:
        log.error("Premium status error for user %d: %s", user.id, e)
        await update.message.reply_text("❌ Could not check premium status. Try again later.")
        return
    if active:
        msg = (
            f"🎖️ *Premium Status: ACTIVE*\n\n"
            f"✅ Aapke paas {PREMIUM_DURATION_DAYS}-din premium access hai!\n"
            f"⏳ Expires: *{(expires or 'N/A')[:10]}* (agar set hai)\n\n"
            f"🔓 Join: @{esc_md(PREMIUM_CHANNEL)}\n\n"
            f"Renew: {PREMIUM_REFERRALS_NEEDED} aur friends join karwao → dobara premium!"
        )
    else:
        msg = (
            f"🎖️ *Premium Status: NOT ACTIVE*\n\n"
            f"Abhi {count}/{PREMIUM_REFERRALS_NEEDED} friends join karwaye hain.\n\n"
            f"🎁 {PREMIUM_REFERRALS_NEEDED} dosto ko invite karo → {PREMIUM_DURATION_DAYS} din FREE premium!\n\n"
            f"👉 /referral se apna link lo aur share karo!"
        )
    await update.message.reply_text(msg, parse_mode="Markdown")

def build_topdeal_msg():
    """Return (text, keyboard) for the single best-discount deal, or (None, None)."""
    items = load_content_items(CONTENT_SOURCE)
    if not items:
        return None, None
    sorted_items = sorted(items, key=lambda x: x.get("discount_val", 0), reverse=True)
    top = sorted_items[0]
    title = top.get("title", "Deal")[:60]
    body = top.get("body", "")[:200]
    link = top.get("link", "")
    tracked = tracked_url(link, top.get("product_id"), title=top.get("title"), price=top.get("price"), discount=top.get("discount"), image=top.get("image")) if link else ""
    msg = f"🏆 *TOP DEAL TODAY*\n\n*{esc_md(title)}*\n\n{body}"
    if tracked:
        msg += f"\n\n👉 [Grab Deal]({tracked})"
    msg += f"\n\n📢 Join @{esc_md(CHANNEL_HANDLE)} for more!"
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🛒 Buy Now", url=tracked or link)],
        [InlineKeyboardButton("📢 Channel", url=f"https://t.me/{CHANNEL_HANDLE}")]
    ])
    return msg, kb

async def topdeal(update, context):
    msg, kb = build_topdeal_msg()
    if not msg:
        await update.message.reply_text("No deals available right now.")
        return
    await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=kb)

async def search(update, context):
    if not context.args:
        await update.message.reply_text("Usage: /search <keyword>\nExample: /search earbuds")
        return
    keyword = " ".join(context.args).lower()
    items = load_content_items(CONTENT_SOURCE)
    matches = [i for i in items
               if keyword in str(i.get("title") or "").lower()
               or keyword in str(i.get("category") or "").lower()]
    if not matches:
        await update.message.reply_text(f"❌ No deals found for '{keyword}'. Try a different keyword.")
        return
    seen = set()
    result = []
    for m in matches:
        pid = m.get("product_id", m.get("title", ""))
        if pid not in seen:
            seen.add(pid)
            disc = m.get("discount", "")
            title = m.get("title", "?")[:50]
            result.append(f"• {title} — {disc}")
            if len(result) >= 5:
                break
    msg = f"🔍 *Search Results for '{esc_md(keyword)}'*\n\n" + "\n".join(result)
    msg += f"\n\n📢 Join @{esc_md(CHANNEL_HANDLE)} for more!"
    if len(msg) > 4000:
        msg = msg[:4000] + "\n\n⚠️ Results truncated. Try a more specific search."
    await update.message.reply_text(msg, parse_mode="Markdown")

async def about(update, context):
    desc = load_config().get("bot", {}).get("description", "A Telegram bot.")
    msg = f"ℹ️ *About This Bot*\n\n{esc_md(desc)}\n\n🤖 *Bot:* @{esc_md(BOT_USERNAME)}\n📢 *Channel:* @{esc_md(CHANNEL_HANDLE)}"
    await update.message.reply_text(msg, parse_mode="Markdown")

async def contact(update, context):
    msg = f"📬 *Contact*\n\nJoin our channel @{esc_md(CHANNEL_HANDLE)} for updates.\nUse /start to see all available commands."
    await update.message.reply_text(msg, parse_mode="Markdown")

async def button_callback(update, context):
    query = update.callback_query
    try:
        await query.answer()
    except Exception:
        pass
    try:
        if query.data == "show_topdeal":
            msg, kb = build_topdeal_msg()
            if not msg:
                await query.edit_message_text("No deals available right now.")
                return
            await query.edit_message_text(msg, parse_mode="Markdown", reply_markup=kb)
            return
        if query.data == CONTENT_CMD:
            item = get_random_item()
            if not item:
                await query.edit_message_text("No content available right now. Check back soon!")
                return
            title = esc_md(str(item.get("title", "Item"))[:60])
            body = render_md(str(item.get("body", ""))[:200])
            link = item.get("link", "")
            tracked = tracked_url(link, title=item.get("title"), price=item.get("price"), discount=item.get("discount"), image=item.get("image")) if link else ""
            msg = f"*{title}*\n\n{body}"
            if tracked:
                msg += f"\n\n👉 [Learn More]({tracked})"
            msg += f"\n\n📢 Join @{esc_md(CHANNEL_HANDLE)} for more!"
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔗 Open", url=tracked or link)],
                [InlineKeyboardButton("📢 Join Channel", url=f"https://t.me/{CHANNEL_HANDLE}")]
            ])
            if query.message and getattr(query.message, "photo", None):
                await query.edit_message_caption(caption=msg, parse_mode="Markdown", reply_markup=kb)
            else:
                await query.edit_message_text(msg, parse_mode="Markdown", reply_markup=kb)
    except BadRequest as e:
        log.warning("Button callback failed (message may be unchanged): %s", e)
    except Exception as e:
        log.warning("Button callback error: %s", e)

async def error_handler(update, context):
    log.error("Update %s caused error: %s", update, context.error)

async def post_referral_reminder(bot: Bot, pin=False):
    try:
        count = await bot.get_chat_member_count(CHANNEL_ID)
    except Exception:
        count = "N/A"
    msg = (
        f"🎯 *Help SmartGahr Reach 100 Members!*\n\n"
        f"👥 Current: *{count}* | Goal: *100*\n\n"
        f"🎯 *FREE PREMIUM ACCESS*\n"
        f"{PREMIUM_UNLOCK} friends ko invite karo → *{PREMIUM_DURATION_DAYS} din FREE premium* unlock! 🔓\n"
        f"Premium me milega:\n"
        f"• Secret deals jo sabko nahi milte\n"
        f"• Early access to loot offers\n"
        f"• Exclusive 50%+ discounts\n\n"
        f"👇 *Get your link:*\n"
        f"👉 @{esc_md(BOT_USERNAME)} pe jao aur /referral type karo"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🎯 Get Your Referral Link", url=f"https://t.me/{BOT_USERNAME}?start=ref")],
        [InlineKeyboardButton("📤 Share Channel", url=f"https://t.me/share/url?url=https://t.me/{CHANNEL_HANDLE}&text=Join%20%40{CHANNEL_HANDLE}%21")]
    ])
    try:
        sent = await bot.send_message(chat_id=CHANNEL_ID, text=msg, parse_mode="Markdown", reply_markup=kb)
        log.info("Referral reminder sent to channel")
        if pin:
            try:
                await bot.pin_chat_message(chat_id=CHANNEL_ID, message_id=sent.message_id)
            except Exception:
                pass
    except Exception as e:
        log.error("Failed to send referral reminder: %s", e)

async def post_top5(bot: Bot, pin=True):
    """Post the top 5 deals by discount to the channel and pin it (B3 conversion boost)."""
    items = load_content_items(CONTENT_SOURCE)
    if not items:
        log.error("Top5: no content items")
        return
    seen, top = set(), []
    for it in sorted(items, key=lambda x: x.get("discount_val", 0), reverse=True):
        pid = it.get("product_id") or it.get("title", "")
        if pid in seen:
            continue
        seen.add(pid)
        top.append(it)
        if len(top) >= 5:
            break
    lines = ["🏆 *TOP 5 DEALS TODAY*\n"]
    for i, it in enumerate(top, 1):
        title = esc_md(str(it.get("title", "Deal"))[:60])
        price = esc_md(str(it.get("price", "")))
        disc = esc_md(str(it.get("discount", "")))
        link = it.get("link", "")
        tracked = tracked_url(link, it.get("product_id"), title=it.get("title"), price=it.get("price"), discount=it.get("discount"), image=it.get("image")) if link else ""
        lines.append(f"*{i}. {title}*\n💸 {price} | 🔻 {disc}")
        if tracked:
            lines.append(f"👉 [Grab Deal]({tracked})")
        lines.append("")
    lines.append(f"🤖 @{esc_md(BOT_USERNAME)} → /topdeal for the best one!")
    msg = "\n".join(lines)
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🤖 Open Bot (topdeal)", url=f"https://t.me/{BOT_USERNAME}?start=topdeal")],
        [InlineKeyboardButton("📢 Join Channel", url=f"https://t.me/{CHANNEL_HANDLE}")],
    ])
    try:
        sent = await bot.send_message(chat_id=CHANNEL_ID, text=msg, parse_mode="Markdown", reply_markup=kb, disable_web_page_preview=True)
        log.info("Top5 posted to channel (msg %s)", sent.message_id)
        if pin:
            try:
                await bot.pin_chat_message(chat_id=CHANNEL_ID, message_id=sent.message_id, disable_notification=True)
                log.info("Top5 pinned")
            except Exception as e:
                log.warning("Pin failed: %s", e)
    except Exception as e:
        log.error("Failed to post top5: %s", e)

async def send_channel_welcome(bot: Bot):
    msg = (
        f"🎉 *Welcome!*\n\n{esc_md(WELCOME_MSG)}\n\n"
        f"👇 *Get started:*\n"
        f"🤖 @{esc_md(BOT_USERNAME)} → /start\n"
        f"📢 Share with friends → earn /referral\n\n"
        f"Let's grow together! 💰"
    )
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🤖 Open Bot", url=f"https://t.me/{BOT_USERNAME}?start=start")]])
    try:
        await bot.send_message(chat_id=CHANNEL_ID, text=msg, parse_mode="Markdown", reply_markup=kb)
        log.info("Channel welcome posted")
    except Exception as e:
        log.error("Failed to send channel welcome: %s", e)

REMINDER_STATE_FILE = "reminder_state.json"

async def _reminder_job(context: ContextTypes.DEFAULT_TYPE):
    # State-gate: orchestrator restarts used to re-fire this immediately (first=10s),
    # flooding the channel with duplicate reminders. Only post if last one was 20h+ ago.
    st = load_json(REMINDER_STATE_FILE, {})
    last = st.get("last_sent")
    if last:
        try:
            dt = datetime.fromisoformat(last)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - dt).total_seconds() < 20 * 3600:
                return
        except Exception:
            pass
    await post_referral_reminder(context.bot)
    st["last_sent"] = datetime.now(timezone.utc).isoformat()
    save_json(REMINDER_STATE_FILE, st)

async def on_join_request(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Approve join-request invites (referral attribution) and record the referral."""
    jr = update.chat_join_request
    if not jr or not jr.from_user:
        return
    uid = jr.from_user.id
    link = (jr.invite_link.link if jr.invite_link else "") or ""
    try:
        await context.bot.approve_chat_join_request(chat_id=jr.chat.id, user_id=uid)
    except Exception as e:
        log.warning("Join-request approve failed for %d: %s", uid, e)
    try:
        from referral import record_join, send_welcome
        if await record_join(link, uid, jr.from_user.username):
            await send_welcome(uid, jr.from_user.username)
    except Exception as e:
        log.warning("Join-request record failed for %d: %s", uid, e)

def run_bot():
    app = Application.builder().token(BOT_TOKEN).build()
    rem_cfg = load_config().get("tasks", {}).get("referral_reminder", {})
    reminder_interval = int(rem_cfg.get("interval_hours", 24)) * 3600
    app.job_queue.run_repeating(_reminder_job, interval=reminder_interval, first=300)

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("premium", premium_cmd))
    app.add_handler(CommandHandler(CONTENT_CMD, random_item))
    app.add_handler(CommandHandler("referral", referral))
    app.add_handler(CommandHandler("topdeal", topdeal))
    app.add_handler(CommandHandler("search", search))
    app.add_handler(CommandHandler("about", about))
    app.add_handler(CommandHandler("contact", contact))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_handler(ChatJoinRequestHandler(on_join_request))
    app.add_error_handler(error_handler)

    log.info("Bot started at @%s. Commands: /start /%s /topdeal /search <query> /referral /about /contact | Reminder every %dh", CHANNEL_ID.replace("@",""), CONTENT_CMD, reminder_interval // 3600)
    app.run_polling(allowed_updates=Update.ALL_TYPES)

async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pin", action="store_true", help="Post & pin referral announcement")
    parser.add_argument("--top5", action="store_true", help="Post & pin Top 5 deals to channel")
    parser.add_argument("--welcome", action="store_true", help="Post welcome message to channel")
    parser.add_argument("--reminder", action="store_true", help="Post referral reminder once")
    parser.add_argument("--loop", action="store_true", help="Run reminder loop every 4 hours")
    args = parser.parse_args()
    if any([args.pin, args.top5, args.welcome, args.reminder, args.loop]):
        async with Bot(token=BOT_TOKEN) as bot:
            if args.pin:
                await post_referral_reminder(bot, pin=True)
            if args.top5:
                await post_top5(bot)
            if args.welcome:
                await send_channel_welcome(bot)
            if args.reminder:
                await post_referral_reminder(bot)
            if args.loop:
                log.info("Starting reminder loop...")
                while True:
                    await post_referral_reminder(bot)
                    await asyncio.sleep(14400)
    else:
        run_bot()

if __name__ == "__main__":
    asyncio.run(main())

