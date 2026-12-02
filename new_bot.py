import html
import os
import threading
import time
from flask import Flask
import telebot
from telebot import types

import database as db

BOT_TOKEN = os.environ.get("BOT_TOKEN", "9109410102:AAEmG1DeZfBAGXfggEhKn8eZoYA_k6kQKCE").strip()
ADMIN_IDS = {
    int(x.strip())
    for x in os.environ.get("ADMIN_IDS", "6640701495").split(",")
    if x.strip().lstrip("-").isdigit()
}
PORT = int(os.environ.get("PORT", 10000))

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is required")

db.init_db()
bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
app = Flask(__name__)


@app.route("/")
def health():
    return "OK", 200


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def admin_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, is_persistent=True)
    kb.row("🎁 Создать розыгрыш", "🎲 Выбрать победителей")
    kb.row("📋 Мои розыгрыши", "📢 Каналы подписки")
    kb.row("❓ Помощь", "🔄 Обновить меню")
    return kb


def cancel_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
    kb.row("❌ Отмена")
    return kb


def user_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, is_persistent=True)
    kb.row("🎉 Активные конкурсы", "✅ Моё участие")
    kb.row("❓ Правила")
    return kb


def parse_channel_line(line: str, fallback_title: str):
    raw = line.strip()
    if not raw:
        return None
    parts = [p.strip() for p in raw.split("|") if p.strip()]
    chat_id = parts[0]
    invite_url = parts[1] if len(parts) > 1 else ""
    title = parts[2] if len(parts) > 2 else ""

    if chat_id.startswith(("https://t.me/", "http://t.me/")):
        slug = chat_id.split("t.me/", 1)[1].split("/")[0]
        if slug and not slug.startswith("+"):
            invite_url = invite_url or chat_id
            chat_id = f"@{slug}"

    if not chat_id.startswith("@") and not chat_id.lstrip("-").isdigit():
        chat_id = f"@{chat_id.lstrip('@')}"

    if not invite_url:
        invite_url = f"https://t.me/{chat_id[1:]}" if chat_id.startswith("@") else "https://t.me/"

    if not title:
        title = chat_id if chat_id.startswith("@") else fallback_title

    return {"chat_id": chat_id, "invite_url": invite_url, "title": title}


def build_channel_markup(gw: dict):
    markup = types.InlineKeyboardMarkup()
    for sp in gw["sponsor_channels"]:
        if sp.get("invite_url", "").startswith("http"):
            markup.add(
                types.InlineKeyboardButton(
                    text=f"📢 Подписаться: {sp['title']}", url=sp["invite_url"]
                )
            )
    btn_text = (
        f"🎁 Участвовать ({gw['participants_count']})"
        if gw["status"] == "active"
        else f"🔒 Завершён ({gw['participants_count']})"
    )
    markup.add(types.InlineKeyboardButton(text=btn_text, callback_data=f"join:{gw['id']}"))
    return markup


def check_all_subscriptions(user_id: int, channels: list[dict]):
    missing = []
    for ch in channels:
        try:
            m = bot.get_chat_member(ch["chat_id"], user_id)
            ok = m.status in ("creator", "administrator", "member") or (
                m.status == "restricted" and getattr(m, "is_member", False)
            )
            if not ok:
                missing.append(ch)
        except Exception:
            missing.append(ch)
    return missing


def execute_draw_and_dm(gw_id: int, count: int, trigger_admin_id: int):
    gw = db.get_giveaway(gw_id)
    if not gw:
        bot.send_message(trigger_admin_id, "Конкурс не найден.", reply_markup=admin_keyboard())
        return

    winners, total = db.pick_winners(gw_id, count)
    if not winners:
        bot.send_message(
            trigger_admin_id,
            f"В конкурсе «{html.escape(gw['title'])}» пока 0 участников.",
            reply_markup=admin_keyboard(),
        )
        return

    lines = []
    for idx, w in enumerate(winners, 1):
        mention = (
            f"@{html.escape(w['username'])}"
            if w["username"]
            else f"<a href='tg://user?id={w['user_id']}'>{html.escape(w['first_name'])}</a>"
        )
        lines.append(
            f"{idx}. {mention} — {html.escape(w['first_name'])} (билет #{w['ticket_number']}, ID: <code>{w['user_id']}</code>)"
        )

    report = (
        f"🎲 <b>Итоги розыгрыша (только для администратора)</b>\n\n"
        f"Конкурс: <b>{html.escape(gw['title'])}</b>\n"
        f"Всего участников: <b>{total}</b>\n"
        f"Выбрано победителей: <b>{len(winners)}</b>\n\n"
        f"🏆 <b>Победители:</b>\n" + "\n".join(lines)
    )

    recipients = set(ADMIN_IDS) | {trigger_admin_id}
    for adm_id in recipients:
        try:
            bot.send_message(adm_id, report, reply_markup=admin_keyboard())
        except Exception:
            pass

    updated_gw = db.get_giveaway(gw_id)
    if updated_gw and updated_gw.get("channel_message_id"):
        try:
            bot.edit_message_reply_markup(
                chat_id=updated_gw["main_channel"]["chat_id"],
                message_id=updated_gw["channel_message_id"],
                reply_markup=build_channel_markup(updated_gw),
            )
        except Exception:
            pass


@bot.message_handler(commands=["start"])
def cmd_start(msg):
    if msg.chat.type != "private":
        return
    uid = msg.from_user.id
    db.set_state(uid, "idle")
    if is_admin(uid):
        bot.send_message(
            uid,
            "👋 <b>Бот-рандомайзер готов.</b>\nИспользуйте готовые кнопки внизу экрана.",
            reply_markup=admin_keyboard(),
        )
    else:
        bot.send_message(
            uid,
            f"👋 Привет! Нажимайте кнопку под постом в канале для участия.\nВаш ID: <code>{uid}</code>",
            reply_markup=user_keyboard(),
        )


@bot.callback_query_handler(func=lambda c: True)
def on_callback(call):
    data = call.data or ""

    if data.startswith("join:"):
        gw_id = int(data.split(":", 1)[1])
        gw = db.get_giveaway(gw_id)
        if not gw:
            bot.answer_callback_query(call.id, "Конкурс не найден.", show_alert=True)
            return
        if gw["status"] != "active":
            bot.answer_callback_query(call.id, "Розыгрыш уже завершён.", show_alert=True)
            return

        channels = [gw["main_channel"]] + gw["sponsor_channels"]
        missing = check_all_subscriptions(call.from_user.id, channels)
        if missing:
            names = ", ".join(c["title"] for c in missing)
            bot.answer_callback_query(
                call.id, f"❌ Для участия подпишитесь на: {names}", show_alert=True
            )
            return

        added, ticket, _ = db.add_participant(
            gw_id,
            call.from_user.id,
            call.from_user.username or "",
            call.from_user.first_name or "Участник",
        )
        if not added:
            bot.answer_callback_query(
                call.id, f"Вы уже участвуете! Ваш билет: #{ticket}", show_alert=True
            )
            return

        bot.answer_callback_query(
            call.id, f"✅ Вы участвуете! Ваш номер: #{ticket}", show_alert=True
        )
        updated_gw = db.get_giveaway(gw_id)
        if updated_gw and updated_gw.get("channel_message_id"):
            try:
                bot.edit_message_reply_markup(
                    chat_id=updated_gw["main_channel"]["chat_id"],
                    message_id=updated_gw["channel_message_id"],
                    reply_markup=build_channel_markup(updated_gw),
                )
            except Exception:
                pass
        return

    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "Доступно только администратору.", show_alert=True)
        return

    if data.startswith("pick_gw:"):
        gw_id = int(data.split(":", 1)[1])
        gw = db.get_giveaway(gw_id)
        bot.answer_callback_query(call.id)
        if not gw:
            return
        kb = types.InlineKeyboardMarkup()
        kb.row(
            types.InlineKeyboardButton("🏆 2 победителя", callback_data=f"run_draw:{gw_id}:2"),
            types.InlineKeyboardButton("🏆 4 победителя", callback_data=f"run_draw:{gw_id}:4"),
        )
        kb.row(
            types.InlineKeyboardButton("🏆 5 победителей", callback_data=f"run_draw:{gw_id}:5"),
            types.InlineKeyboardButton("✏️ Своё число", callback_data=f"custom_draw:{gw_id}"),
        )
        bot.send_message(
            call.from_user.id,
            f"🎯 Конкурс: <b>{html.escape(gw['title'])}</b>\nУчастников: <b>{gw['participants_count']}</b>\n\nСколько победителей выбрать?",
            reply_markup=kb,
        )
        return

    if data.startswith("custom_draw:"):
        gw_id = int(data.split(":", 1)[1])
        db.set_state(call.from_user.id, "await_custom_draw", {"gw_id": gw_id})
        bot.answer_callback_query(call.id)
        bot.send_message(
            call.from_user.id,
            "Введите нужное количество победителей числом (например, 3 или 10):",
            reply_markup=cancel_keyboard(),
        )
        return

    if data.startswith("run_draw:"):
        _, gw_id_s, cnt_s = data.split(":")
        bot.answer_callback_query(call.id)
        execute_draw_and_dm(int(gw_id_s), int(cnt_s), call.from_user.id)


@bot.message_handler(func=lambda m: m.chat.type == "private")
def on_private_message(msg):
    uid = msg.from_user.id
    text = (msg.text or "").strip()

    if text == "🔄 Обновить меню":
        return cmd_start(msg)

    if not is_admin(uid):
        if text == "🎉 Активные конкурсы":
            active = db.list_giveaways(active_only=True)
            body = (
                "\n".join(
                    f"{i+1}. <b>{html.escape(g['title'])}</b> ({g['participants_count']} уч.)"
                    for i, g in enumerate(active)
                )
                if active
                else "Активных конкурсов пока нет."
            )
            bot.send_message(uid, body, reply_markup=user_keyboard())
        elif text == "✅ Моё участие":
            mine = db.get_user_participations(uid)
            body = (
                "\n".join(
                    f"• {html.escape(r['title'])} — билет #{r['ticket_number']}" for r in mine
                )
                if mine
                else "Вы ещё не участвуете ни в одном конкурсе."
            )
            bot.send_message(uid, body, reply_markup=user_keyboard())
        else:
            bot.send_message(
                uid,
                "Подпишитесь на каналы в посте и нажмите кнопку «Участвовать».",
                reply_markup=user_keyboard(),
            )
        return

    if text == "❌ Отмена":
        db.set_state(uid, "idle")
        bot.send_message(uid, "Отменено.", reply_markup=admin_keyboard())
        return

    if text in ("🎁 Создать розыгрыш", "/new"):
        db.set_state(uid, "await_title", {})
        bot.send_message(uid, "1/5. Введите название конкурса:", reply_markup=cancel_keyboard())
        return

    if text in ("🎲 Выбрать победителей", "/draw"):
        db.set_state(uid, "idle")
        active = db.list_giveaways(active_only=True)
        if not active:
            bot.send_message(uid, "Нет активных конкурсов.", reply_markup=admin_keyboard())
            return
        kb = types.InlineKeyboardMarkup()
        for g in active:
            kb.add(
                types.InlineKeyboardButton(
                    f"{g['title']} ({g['participants_count']} уч.)",
                    callback_data=f"pick_gw:{g['id']}",
                )
            )
        bot.send_message(uid, "Выберите конкурс для ручного подведения итогов:", reply_markup=kb)
        return

    if text in ("📋 Мои розыгрыши", "/list"):
        all_gw = db.list_giveaways()
        body = (
            "\n".join(
                f"{i+1}. <b>{html.escape(g['title'])}</b> — {'🟢' if g['status']=='active' else '✅'} {g['participants_count']} уч."
                for i, g in enumerate(all_gw)
            )
            if all_gw
            else "Конкурсов пока нет."
        )
        bot.send_message(uid, body, reply_markup=admin_keyboard())
        return

    if text == "📢 Каналы подписки":
        active = db.list_giveaways(active_only=True)
        if not active:
            bot.send_message(uid, "Нет активных конкурсов.", reply_markup=admin_keyboard())
            return
        lines = []
        for g in active:
            chs = [g["main_channel"]] + g["sponsor_channels"]
            lines.append(
                f"• <b>{html.escape(g['title'])}</b>: {', '.join(c['chat_id'] for c in chs)}"
            )
        bot.send_message(
            uid,
            "📢 <b>Проверяемые каналы:</b>\n\n" + "\n".join(lines),
            reply_markup=admin_keyboard(),
        )
        return

    if text in ("❓ Помощь", "/help"):
        bot.send_message(
            uid,
            "1. Добавьте бота админом в свой канал и каналы-спонсоры.\n"
            "2. Нажмите «🎁 Создать розыгрыш» — бот отправит пост с кнопкой в канал.\n"
            "3. В нужный день нажмите «🎲 Выбрать победителей» — итоги придут только вам в личку.",
            reply_markup=admin_keyboard(),
        )
        return

    step, data = db.get_state(uid)

    if step == "await_title":
        db.set_state(uid, "await_post", {"title": text})
        bot.send_message(uid, "2/5. Введите текст поста для канала:", reply_markup=cancel_keyboard())
    elif step == "await_post":
        data["post_text"] = text
        db.set_state(uid, "await_main", data)
        bot.send_message(
            uid,
            "3/5. Укажите основной канал (@channel или ID -100...):",
            reply_markup=cancel_keyboard(),
        )
    elif step == "await_main":
        main_ch = parse_channel_line(text, "Основной канал")
        if not main_ch:
            bot.send_message(uid, "Укажите корректный @channel или ID.")
            return
        data["main_channel"] = main_ch
        db.set_state(uid, "await_sponsors", data)
        bot.send_message(
            uid,
            "4/5. Укажите доп. каналы-спонсоры (по одному в строке: <code>@sponsor | https://t.me/sponsor</code>) или напишите <b>Нет</b>:",
            reply_markup=cancel_keyboard(),
        )
    elif step == "await_sponsors":
        sponsors = []
        if text.lower() not in ("нет", "пропустить", "-", "skip"):
            for i, line in enumerate(text.replace(",", "\n").splitlines(), 1):
                ch = parse_channel_line(line, f"Спонсор {i}")
                if ch:
                    sponsors.append(ch)
        data["sponsor_channels"] = sponsors
        db.set_state(uid, "await_count", data)
        bot.send_message(
            uid,
            "5/5. Сколько победителей выбрать по умолчанию (например: 2, 4 или 5)?",
            reply_markup=cancel_keyboard(),
        )
    elif step == "await_count":
        cnt = int(text) if text.isdigit() and int(text) > 0 else 2
        gw_id = db.create_giveaway(
            data["title"], data["post_text"], data["main_channel"], data["sponsor_channels"], cnt
        )
        db.set_state(uid, "idle")
        gw = db.get_giveaway(gw_id)
        try:
            sent = bot.send_message(
                gw["main_channel"]["chat_id"],
                f"<b>{html.escape(gw['title'])}</b>\n\n{html.escape(gw['post_text'])}",
                reply_markup=build_channel_markup(gw),
            )
            db.set_channel_message_id(gw_id, sent.message_id)
            bot.send_message(
                uid,
                f"✅ Пост опубликован в {html.escape(gw['main_channel']['chat_id'])}!",
                reply_markup=admin_keyboard(),
            )
        except Exception as err:
            bot.send_message(
                uid,
                f"⚠️ Конкурс сохранён, но не удалось отправить пост в канал: <code>{html.escape(str(err))}</code>\nПроверьте, что бот добавлен админом.",
                reply_markup=admin_keyboard(),
            )
    elif step == "await_custom_draw" and "gw_id" in data:
        if not text.isdigit() or int(text) < 1:
            bot.send_message(uid, "Введите число больше 0.")
            return
        gw_id = data["gw_id"]
        db.set_state(uid, "idle")
        execute_draw_and_dm(gw_id, int(text), uid)


if __name__ == "__main__":
    threading.Thread(
        target=lambda: app.run(host="0.0.0.0", port=PORT, use_reloader=False),
        daemon=True,
    ).start()

    bot.delete_webhook(drop_pending_updates=True)
    bot.set_my_commands(
        [
            types.BotCommand("start", "Открыть меню с кнопками"),
            types.BotCommand("new", "Создать розыгрыш"),
            types.BotCommand("draw", "Выбрать победителей"),
            types.BotCommand("list", "Мои розыгрыши"),
            types.BotCommand("help", "Помощь"),
        ]
    )

    while True:
        try:
            bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=25)
        except Exception as err:
            print(f"Polling retry after error: {err}")
            time.sleep(3)
