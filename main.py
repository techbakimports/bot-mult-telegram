"""
Bot Telegram - Arquivo Principal
Executa o bot e registra todos os handlers
"""
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    CallbackQueryHandler,
    MessageHandler,
    filters,
)
from config import TOKEN, CARTEIRA_BOT_USERNAME
from utils import is_authorized
from handlers import status, whois_lookup, ping_site
from tools import (
    encurtar_url,
    gerar_qrcode,
    process_audio,
    clima,
    gerar_imagem,
    converter_imagem,
)
from button_handler import button_handler, show_menu
from sorteio import sortear, handle_sorteio_input


# ❌ /cancelar
async def cancelar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancela qualquer operação pendente"""
    if not is_authorized(update):
        return
    awaiting = context.user_data.get('awaiting_command')
    if awaiting:
        context.user_data['awaiting_command'] = None
        for key in list(context.user_data.keys()):
            if key.startswith('sort_') and key != 'awaiting_command':
                del context.user_data[key]
        await update.message.reply_text("✅ Operação cancelada.")
    else:
        await update.message.reply_text("ℹ️ Nenhuma operação pendente.")


# 🚀 /start
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando inicial do bot"""
    if not is_authorized(update):
        # Esse bot cuida só das ferramentas; a Carteira agora é um bot à parte.
        chat = update.effective_chat
        if update.message and chat and chat.type == "private":
            if CARTEIRA_BOT_USERNAME:
                await update.message.reply_text(
                    "🔒 Esse bot agora cuida só das ferramentas (rede, imagem, áudio…).\n"
                    "Pra carteira, use o botão abaixo.",
                    reply_markup=InlineKeyboardMarkup(
                        [[InlineKeyboardButton("💰 Abrir bot da Carteira", url=f"https://t.me/{CARTEIRA_BOT_USERNAME}")]]
                    ),
                )
            else:
                await update.message.reply_text(
                    "🔒 Esse bot agora cuida só das ferramentas (rede, imagem, áudio…). "
                    "A carteira foi pra outro bot."
                )
        return

    # Criar os botões inline com todas as opções
    keyboard = [
        [InlineKeyboardButton("Status", callback_data="status"), InlineKeyboardButton("Whois", callback_data="whois")],
        [InlineKeyboardButton("Ping Site", callback_data="ping_site"), InlineKeyboardButton("Encurtar URL", callback_data="encurta")],
        [InlineKeyboardButton("QR Code", callback_data="qrcode"), InlineKeyboardButton("Áudio", callback_data="audio")],
        [InlineKeyboardButton("Clima", callback_data="clima"), InlineKeyboardButton("Imagem", callback_data="imagem")],
        [InlineKeyboardButton("Converter Img", callback_data="conv_img")],
        [InlineKeyboardButton("🎲 Sorteio", callback_data="sorteio")],
    ]

    reply_markup = InlineKeyboardMarkup(keyboard)

    await update.message.reply_text(
        "Bot online e funcionando!\n\nEscolha uma opção:",
        reply_markup=reply_markup
    )


# 📨 Handler para mensagens de texto quando um comando está aguardando input
async def handle_input_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Processa mensagens quando um comando está aguardando input"""
    if not is_authorized(update):
        return
    
    # Verificar se há um comando aguardando
    awaiting_cmd = context.user_data.get('awaiting_command')
    if not awaiting_cmd:
        return
    
    msg_text = update.message.text.strip()

    try:
        if await handle_sorteio_input(update, context):
            return

        if awaiting_cmd == 'clima':
            # Buscar clima
            context.args = msg_text.split()
            await clima(update, context)
            context.user_data['awaiting_command'] = None

        elif awaiting_cmd == 'imagem':
            context.args = [msg_text]
            await gerar_imagem(update, context)
            context.user_data['awaiting_command'] = None

    except Exception as e:
        await update.message.reply_text(f"❌ Erro: {str(e)}")
        context.user_data['awaiting_command'] = None


# 🤖 Main
def main():
    """Função principal que inicia o bot"""
    app = ApplicationBuilder().token(TOKEN).build()

    # Handlers dos comandos
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancelar", cancelar))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("whois", whois_lookup))
    app.add_handler(CommandHandler("ping_site", ping_site))
    app.add_handler(CommandHandler("encurta", encurtar_url))
    app.add_handler(CommandHandler("qrcode", gerar_qrcode))
    app.add_handler(CommandHandler("audio", process_audio))
    app.add_handler(CommandHandler("clima", clima))
    app.add_handler(CommandHandler("imagem", gerar_imagem))
    app.add_handler(CommandHandler("conv_img", converter_imagem))
    app.add_handler(CommandHandler("sortear", sortear))

    # Handler para capturar mensagens quando um comando está aguardando input
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_input_message))

    # Handler dos botões inline
    app.add_handler(CallbackQueryHandler(button_handler))
    
    print("✅ Bot iniciado...")
    app.run_polling(
        drop_pending_updates=True,
        allowed_updates=Update.ALL_TYPES,
    )


if __name__ == "__main__":
    main()
