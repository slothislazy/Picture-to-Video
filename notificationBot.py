import gspread
from oauth2client.service_account import ServiceAccountCredentials
from googleapiclient.discovery import build
from telegram import Update, KeyboardButton, ReplyKeyboardMarkup
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters
import datetime
from zoneinfo import ZoneInfo
from datetime import time as dt_time

# ===== Google Sheets Setup =====
SCOPE = ["https://spreadsheets.google.com/feeds","https://www.googleapis.com/auth/drive"]
CREDS = ServiceAccountCredentials.from_json_keyfile_name("service_account.json", SCOPE)
CLIENT = gspread.authorize(CREDS)

CLASS_SHEET = CLIENT.open("Sample Class Form (Responses)").worksheet("Sheet2")
STUDENT_SHEET = CLIENT.open("Sample Class Form (Responses)").worksheet("Sheet3")
TELEGRAM_SHEET = CLIENT.open("Sample Class Form (Responses)").worksheet("Sheet4")


TZ = ZoneInfo("Asia/Jakarta")  # set your timezone

# Build Drive client (reuse your service account creds)
DRIVE = build("drive", "v3", credentials=CREDS)

def _escape_drive_name(name: str) -> str:
    # Escape single quotes for Drive queries
    return name.replace("'", r"\'")


def _drive_search(name: str, parent_id: str | None, is_folder: bool):
    """
    Find items by exact name under an optional parent.
    Returns a list of {id, name, mimeType}.
    """
    q_parts = [f"name = '{_escape_drive_name(name)}'", "trashed = false"]
    if parent_id:
        q_parts.append(f"'{parent_id}' in parents")
    if is_folder:
        q_parts.append("mimeType = 'application/vnd.google-apps.folder'")
    q = " and ".join(q_parts)

    resp = DRIVE.files().list(
        q=q,
        pageSize=10,
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
        fields="files(id,name,mimeType,parents)"
    ).execute()
    return resp.get("files", [])

def _resolve_path(path_str: str) -> dict | None:
    """
    Walk a Drive-style path like:
      Class Information_Files_/Risoles & Soesmaker Class.Recipe URL.080153.pdf
    Returns the final file metadata dict or None if not found.
    Assumes the path starts from 'My Drive' root.
    """
    segments = [seg.strip() for seg in path_str.split("/") if seg.strip()]
    if not segments:
        return None

    parent_id = "root"  # start at My Drive root

    # Traverse all but the last segment as folders
    for folder_name in segments[:-1]:
        candidates = _drive_search(folder_name, parent_id, is_folder=True)
        if not candidates:
            return None
        # If multiple folders share the same name, pick the first
        parent_id = candidates[0]["id"]

    # Find the final item (file)
    file_name = segments[-1]
    files = _drive_search(file_name, parent_id, is_folder=False)
    if not files:
        return None
    # Pick the first exact match
    return files[0]


def get_drive_link(path_str: str) -> str | None:
    """
    Resolve a Drive-style path to a file, return its sharable link.
    Example path:
      "Class Information_Files_/Stawberry Shortcake Class.Recipe URL.075952.pdf"
    """
    meta = _resolve_path(path_str)   # reusing the _resolve_path from before
    if not meta:
        return None
    return f"https://drive.google.com/file/d/{meta['id']}/view?usp=sharing"


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.message.from_user
    chat_id = update.effective_chat.id
    button = KeyboardButton("📱 Share my phone number", request_contact=True)

    TELEGRAM_SHEET.append_row([
        str(user.id),
        user.first_name or "",
        user.last_name or "",
        user.username or "",
        chat_id,
        datetime.datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
    ])

    await update.message.reply_text(
        f"Hi {user.first_name}! 👋\n"
        "📱 Please share your phone number to register.",
        reply_markup=ReplyKeyboardMarkup([[button]], one_time_keyboard=True, resize_keyboard=True)
    )

async def handle_contact(update: Update, context: ContextTypes.DEFAULT_TYPE):
    contact = update.message.contact
    phone = contact.phone_number
    user_id = update.effective_user.id

    cell = TELEGRAM_SHEET.find(str(user_id))
    if cell:
        row_num = cell.row
        TELEGRAM_SHEET.update_cell(row_num, 7, phone)

    await update.message.reply_text("✅ Thanks! Phone number saved.\n " \
    "You will receive notifications about your upcoming classes!")

async def handle_check_class(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cell = TELEGRAM_SHEET.find(str(user_id))

    if not cell:
        await update.message.reply_text("❌ You are not registered. Please use /start to register.")
        return

    phone = TELEGRAM_SHEET.cell(cell.row, 7).value

    if not phone:
        await update.message.reply_text("❌ Phone number not found. Please share your contact using /start.")
        return

    records = STUDENT_SHEET.get_all_records()
    match_classes = []
    now = datetime.datetime.now(TZ)

    for record in records:
        if phone[2:] == str(record.get("Phone Number")):
            match_classes.append(record.get("Class"))    

    if match_classes:
        for classes in match_classes:
            class_records = CLASS_SHEET.get_all_records()
            for class_record in class_records:
                class_time_str = class_record.get("Time")
                if classes == class_record.get("Class"):
                    class_datetime = datetime.datetime.strptime(class_time_str, "%m/%d/%Y %H:%M:%S").replace(tzinfo=TZ)
                    
                    if now < class_datetime:
                        await update.message.reply_text(
                            f"📚Upcoming Class!\n\n"
                            f"Class: {class_record.get('Class')}\n"
                            f"Date & Time: {class_datetime}\n"
                            f"Teacher: {class_record.get('Teacher')}\n"
                        )
    else:
        await update.message.reply_text("❌ No upcoming classes found.")

# === Ping Handler ===
async def handle_ping(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message:
        sent_time = update.message.date
        reply_time = datetime.datetime.now(datetime.timezone.utc) 
        latency = (reply_time - sent_time).total_seconds()
        await update.message.reply_text(f"Pong! 🏓\nReply time: {latency:.3f} seconds.")

async def daily_reminders(context: ContextTypes.DEFAULT_TYPE):
    bot = context.bot

    telegram_records = TELEGRAM_SHEET.get_all_records()
    student_records = STUDENT_SHEET.get_all_records()
    class_records = CLASS_SHEET.get_all_records()


    for record in telegram_records:
        phone = str(record.get("Phone Number"))
        for student in student_records:
            if phone[2:] == str(student.get("Phone Number")):
                class_name = student.get("Class")
                for class_record in class_records:
                    if class_name == class_record.get("Class"):
                        class_time_str = class_record.get("Time")
                        class_datetime = datetime.datetime.strptime(class_time_str, "%m/%d/%Y %H:%M:%S").replace(tzinfo=TZ)
                        
                        today = datetime.datetime.now(TZ).date()
                        tomorrow = today + datetime.timedelta(days=1)

                        link = get_drive_link(class_record.get("Recipe URL"))

                        if tomorrow == class_datetime.date():
                            await bot.send_message(
                                record.get("Chat ID"),
                                f"📢 Reminder: You have an upcoming class!\n\n"
                                f"📚 Class: {class_record.get('Class')}\n"
                                f"👩‍🏫 Teacher: {class_record.get('Teacher')}\n"
                                f"🗓 Date & Time: {class_datetime}\n"
                                f"🔗 Zoom Link: {class_record.get('Zoom Link')}\n"
                                f"📄 Recipe: {link if link else 'No link available'}"
                            )

# === Main Function to Start the Bot ===
def main():
    TOKEN = "8227612929:AAGY0T9hQCIMxuJUEbCb14HQ8SMApGwryKs"
    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", handle_start))
    app.add_handler(CommandHandler("check_class", handle_check_class))
    app.add_handler(CommandHandler("ping", handle_ping))

    app.add_handler(MessageHandler(filters.CONTACT, handle_contact))

    #Schedule job at 12:00 Jakarta time
    app.job_queue.run_daily(
        daily_reminders,
        time=dt_time(hour=14, minute=17, tzinfo=TZ),
        name="daily_broadcast_job"
    )

    app.run_polling(close_loop=False)

if __name__ == "__main__":
    main()
