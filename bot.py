import os
import re
import hashlib
import time
import threading
import json
import requests
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ApplicationBuilder, MessageHandler, CommandHandler, filters, ContextTypes

# ── Config ───────────────────────────────────────────────────────────────────
TELEGRAM_TOKEN  = os.environ["TELEGRAM_TOKEN"]
SHOPEE_APP_ID   = os.environ["SHOPEE_APP_ID"]
SHOPEE_SECRET   = os.environ["SHOPEE_SECRET"]
SUPABASE_URL    = os.environ["SUPABASE_URL"]
SUPABASE_KEY    = os.environ["SUPABASE_KEY"]

SHOPEE_API_URL  = "https://open-api.affiliate.shopee.sg/graphql"

# ── Supabase Helpers ─────────────────────────────────────────────────────────
def supabase_headers() -> dict:
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json"
    }

def is_returning_user(user_id: int) -> bool:
    try:
        res = requests.get(
            f"{SUPABASE_URL}/rest/v1/users?user_id=eq.{user_id}&select=user_id",
            headers=supabase_headers(),
            timeout=5
        )
        return len(res.json()) > 0
    except Exception as e:
        print(f"[WARN] Supabase unavailable (is_returning_user): {e}")
        return True  # skip saving if DB is down

def save_user(user_id: int, first_name: str):
    try:
        requests.post(
            f"{SUPABASE_URL}/rest/v1/users",
            headers={**supabase_headers(), "Prefer": "ignore-duplicates"},
            json={"user_id": user_id, "first_name": first_name},
            timeout=5
        )
    except Exception as e:
        print(f"[WARN] Supabase unavailable (save_user): {e}")

def log_request(user_id: int, original_url: str, converted_url: str):
    try:
        requests.post(
            f"{SUPABASE_URL}/rest/v1/requests",
            headers=supabase_headers(),
            json={"user_id": user_id, "original_url": original_url, "converted_url": converted_url},
            timeout=5
        )
    except Exception as e:
        print(f"[WARN] Supabase unavailable (log_request): {e}")

def supabase_keepalive():
    """Ping Supabase every 12 hours so the free project is never paused for inactivity."""
    while True:
        try:
            requests.get(
                f"{SUPABASE_URL}/rest/v1/users?select=user_id&limit=1",
                headers=supabase_headers(),
                timeout=10
            )
            print("[INFO] Supabase keep-alive ping sent")
        except Exception as e:
            print(f"[WARN] Supabase keep-alive failed: {e}")
        time.sleep(12 * 60 * 60)

# ── Shopee Affiliate API ─────────────────────────────────────────────────────
def generate_auth_header(app_id: str, secret: str, payload: str) -> dict:
    timestamp = str(int(time.time()))
    raw = f"{app_id}{timestamp}{payload}{secret}"
    signature = hashlib.sha256(raw.encode()).hexdigest()
    return {
        "Content-Type": "application/json",
        "Authorization": f"SHA256 Credential={app_id},Timestamp={timestamp},Signature={signature}"
    }

def convert_to_affiliate_link(original_url: str) -> str | None:
    query = f"""
    mutation {{
        generateShortLink(
            input: {{
                originUrl: "{original_url}"
                subIds: ["tgbot"]
            }}
        ) {{
            shortLink
        }}
    }}
    """
    body = json.dumps({"query": query}, separators=(',', ':'))
    try:
        headers = generate_auth_header(SHOPEE_APP_ID, SHOPEE_SECRET, body)
        response = requests.post(SHOPEE_API_URL, data=body, headers=headers, timeout=15)
        data = response.json()
        return data["data"]["generateShortLink"]["shortLink"]
    except KeyError:
        return None
    except Exception as e:
        print(f"[ERROR] {type(e).__name__}: {e}")
        return None

# ── Link Detection ───────────────────────────────────────────────────────────
SHOPEE_PATTERN = re.compile(
    r"https?://(?:\w+\.)*(?:shopee\.sg|shp\.ee)[^\s]*",
    re.IGNORECASE
)

def find_shopee_links(text: str) -> list[str]:
    return SHOPEE_PATTERN.findall(text)

# ── Admin Config ─────────────────────────────────────────────────────────────
ADMIN_USER_ID = 47474262

# ── Telegram Handlers ────────────────────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_id = user.id
    first_name = user.first_name or "there"

    if not is_returning_user(user_id):
        save_user(user_id, first_name)
    await update.message.reply_text(
            "⚡ kinbot activated ⚡\n\n"
            "send me up to 5 shopee links each time.\n\n"
            "exclusive vouchers apply to:\n"
            "• blue cashback label items\n"
            "• min spend must be met"
        )

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message or not message.text:
        return

    links = find_shopee_links(message.text)
    if not links:
        await message.reply_text(
            "at the moment, kinbot only specialises in shopee link conversions.\n\n"
            "please send a valid link or speak to the real Kin at <a href=\"https://t.me/+T13IKhLCbxxmZDk1\">@thegoodlist</a> 😊",
            parse_mode=ParseMode.HTML
        )
        return

    if len(links) > 5:
        await message.reply_text("⚠️ Please send up to 5 links at a time!")
        return

    await message.reply_text("converting your link...")

    reply_lines = []
    for link in links:
        affiliate_link = convert_to_affiliate_link(link)
        if affiliate_link:
            reply_lines.append(affiliate_link)
            log_request(update.effective_user.id, link, affiliate_link)
        else:
            reply_lines.append(f"⚠️ Could not convert: {link}")

    if reply_lines:
        converted = "\n".join(reply_lines)
        await message.reply_text(
            f"💌 here's your converted link(s)\n\n"
            f"{converted}\n\n"
            "<i>you've unlocked the exclusive pricing!</i>\n\n"
            "p.s. if the voucher doesn't show, remove the item from your cart, click into the link again then add to cart",
            parse_mode=ParseMode.HTML
        )

async def announce(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_USER_ID:
        await update.message.reply_text("⛔ you are not authorised to use this command.")
        return

    if not context.args:
        await update.message.reply_text("usage: /announce your message here")
        return

    message_text = " ".join(context.args)

    # Fetch all user IDs from Supabase
    try:
        res = requests.get(
            f"{SUPABASE_URL}/rest/v1/users?select=user_id",
            headers=supabase_headers(),
            timeout=10
        )
        users = res.json()
    except Exception as e:
        await update.message.reply_text(f"⚠️ could not reach the database: {e}")
        return

    success, failed = 0, 0
    for user in users:
        try:
            await context.bot.send_message(chat_id=user["user_id"], text=message_text)
            success += 1
        except Exception as e:
            print(f"[ERROR] Could not send to {user['user_id']}: {e}")
            failed += 1

    await update.message.reply_text(
        "✅ announcement sent!\n\n"
        f"• delivered: {success}\n"
        f"• failed: {failed}"
    )

# ── Main ─────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("announce", announce))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    threading.Thread(target=supabase_keepalive, daemon=True).start()
    print("✅ Bot is running...")
    app.run_polling()
