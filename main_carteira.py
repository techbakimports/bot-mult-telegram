"""
Bot Telegram - Carteira
Bot dedicado só à Carteira (Mini App). Sem menu por texto: tudo acontece no Mini App,
o chat só serve pro /start (botão "Abrir Carteira") e pros avisos do admin (pedidos de
acesso, lembretes da agenda).
"""
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    CallbackQueryHandler,
)
import acesso
import onedrive
from config import CARTEIRA_BOT_TOKEN, WEBAPP_URL
from utils import is_authorized
from webapp import start_webapp, stop_webapp, notificar_liberado
from agenda import iniciar_agenda, parar_agenda, handle_recebido_callback


# 🚀 /start
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Único ponto de entrada: abre o Mini App. Acesso é decidido lá dentro (login/PIN)."""
    chat = update.effective_chat
    if WEBAPP_URL and update.message and chat and chat.type == "private":
        await update.message.reply_text(
            "💰 Carteira de gastos\n\nToque no botão para entrar.",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("💰 Abrir Carteira", web_app=WebAppInfo(url=WEBAPP_URL))]]
            ),
        )


async def handle_acesso_callback(query, context: ContextTypes.DEFAULT_TYPE):
    """Aprova/recusa pedido de acesso à Carteira: acesso_ok_<id> ou acesso_no_<id>. Só o admin."""
    partes = query.data.split("_")
    if len(partes) != 3 or partes[1] not in ("ok", "no") or not partes[2].isdigit():
        await query.edit_message_text("⚠️ Pedido de acesso inválido.")
        return
    uid = int(partes[2])
    if not acesso.id_valido(uid) or uid == acesso.ADMIN_ID:
        await query.edit_message_text("⚠️ Pedido de acesso inválido.")
        return
    if partes[1] == "ok":
        acesso.definir(uid, "ativo")
        await query.edit_message_text(f"✅ Acesso à Carteira liberado ao ID {uid}.")
        await notificar_liberado(context.bot, uid)
    else:
        acesso.definir(uid, "negado")
        await query.edit_message_text(f"🚫 Acesso do ID {uid} bloqueado.")


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Callbacks de acesso (acesso_ok_<id> / acesso_no_<id>) — só o administrador."""
    if not is_authorized(update):
        return
    query = update.callback_query
    await query.answer()
    if query.data.startswith("acesso_"):
        await handle_acesso_callback(query, context)


async def _iniciar_servicos(application):
    await start_webapp(application)
    await iniciar_agenda(application)
    await onedrive.iniciar_sync_investimentos(application)


async def _parar_servicos(application):
    await onedrive.parar_sync_investimentos(application)
    await parar_agenda(application)
    await stop_webapp(application)


# 🤖 Main
def main():
    """Função principal que inicia o bot da carteira"""
    app = (
        ApplicationBuilder()
        .token(CARTEIRA_BOT_TOKEN)
        .post_init(_iniciar_servicos)
        .post_shutdown(_parar_servicos)
        .build()
    )

    app.add_handler(CommandHandler("start", start))

    # Botão "Recebido" do aviso da agenda: vale para qualquer usuário com acesso (age só no próprio banco).
    # Precisa vir ANTES do handler geral, que só atende o administrador.
    app.add_handler(CallbackQueryHandler(handle_recebido_callback, pattern=r"^rec_[0-9]{1,15}(_[sn])?$"))

    app.add_handler(CallbackQueryHandler(callback_handler))

    print("✅ Bot da Carteira iniciado...")
    app.run_polling(
        drop_pending_updates=True,
        allowed_updates=Update.ALL_TYPES,
    )


if __name__ == "__main__":
    main()
