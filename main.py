"""
Bot Telegram - Arquivo Principal
Executa o bot e registra todos os handlers
"""
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    CallbackQueryHandler,
    MessageHandler,
    filters,
)
from config import TOKEN, WEBAPP_URL
from utils import is_authorized
from handlers import status, whois_lookup, ping_site
from tools import (
    encurtar_url,
    gerar_qrcode,
    baixar_media,
    process_audio,
    clima,
    fazer_download,
    gerar_imagem,
    converter_imagem,
)
from button_handler import button_handler, show_menu
from wallet import handle_wallet_input, handle_wallet_photo
from sorteio import sortear, handle_sorteio_input
from webapp import start_webapp, stop_webapp
from agenda import iniciar_agenda, parar_agenda, handle_recebido_callback


# ❌ /cancelar
async def cancelar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancela qualquer operação pendente"""
    if not is_authorized(update):
        return
    awaiting = context.user_data.get('awaiting_command')
    if awaiting:
        context.user_data['awaiting_command'] = None
        for key in list(context.user_data.keys()):
            if key.startswith(('wallet_', 'sort_')) and key != 'awaiting_command':
                del context.user_data[key]
        await update.message.reply_text("✅ Operação cancelada.")
    else:
        await update.message.reply_text("ℹ️ Nenhuma operação pendente.")


# 🚀 /start
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando inicial do bot"""
    if not is_authorized(update):
        # Outras pessoas só enxergam a Carteira (Mini App); o acesso é decidido no login dela.
        chat = update.effective_chat
        if WEBAPP_URL and update.message and chat and chat.type == "private":
            await update.message.reply_text(
                "💰 Carteira de gastos\n\nToque no botão para entrar.",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("💰 Abrir Carteira", web_app=WebAppInfo(url=WEBAPP_URL))]]
                ),
            )
        return

    # Criar os botões inline com todas as opções
    keyboard = [
        [InlineKeyboardButton("Status", callback_data="status"), InlineKeyboardButton("Whois", callback_data="whois")],
        [InlineKeyboardButton("Ping Site", callback_data="ping_site"), InlineKeyboardButton("Encurtar URL", callback_data="encurta")],
        [InlineKeyboardButton("QR Code", callback_data="qrcode"), InlineKeyboardButton("Baixar", callback_data="baixar")],
        [InlineKeyboardButton("Áudio", callback_data="audio"), InlineKeyboardButton("Clima", callback_data="clima")],
        [InlineKeyboardButton("Imagem", callback_data="imagem"), InlineKeyboardButton("Converter Img", callback_data="conv_img")],
        [InlineKeyboardButton("🎲 Sorteio", callback_data="sorteio"), InlineKeyboardButton("💰 Carteira", callback_data="carteira")],
    ]
    if WEBAPP_URL:
        keyboard.append([InlineKeyboardButton("📱 Carteira (app)", web_app=WebAppInfo(url=WEBAPP_URL))])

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
        if await handle_wallet_input(update, context):
            return

        if await handle_sorteio_input(update, context):
            return

        if awaiting_cmd == 'baixar':
            # Baixar vídeo/áudio
            context.user_data['download_url'] = msg_text
            
            # Mostrar menu de qualidades
            keyboard = [
                [InlineKeyboardButton("🎬 360p (Rápido)", callback_data="qual_360p")],
                [InlineKeyboardButton("🎥 480p (Normal)", callback_data="qual_480p")],
                [InlineKeyboardButton("🎞️ 720p (HD)", callback_data="qual_720p")],
                [InlineKeyboardButton("🎵 Áudio MP3", callback_data="qual_audio")],
                [InlineKeyboardButton("❌ Cancelar", callback_data="qual_cancel")]
            ]
            reply_markup = InlineKeyboardMarkup(keyboard)
            await update.message.reply_text(
                "📥 Escolha a qualidade desejada:\n\n"
                "🎬 360p - Melhor velocidade\n"
                "🎥 480p - Bom equilíbrio\n"
                "🎞️ 720p - Melhor qualidade\n"
                "🎵 Áudio - Apenas som em MP3",
                reply_markup=reply_markup
            )
            context.user_data['awaiting_command'] = None
        
        elif awaiting_cmd == 'clima':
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


async def handle_photo_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Roteia fotos para o handler da wallet quando esperando a foto de um item (leitura por IA)."""
    if not is_authorized(update):
        return
    await handle_wallet_photo(update, context)


async def _iniciar_servicos(application):
    await start_webapp(application)
    await iniciar_agenda(application)


async def _parar_servicos(application):
    await parar_agenda(application)
    await stop_webapp(application)


# 🤖 Main
def main():
    """Função principal que inicia o bot"""
    app = (
        ApplicationBuilder()
        .token(TOKEN)
        .post_init(_iniciar_servicos)     # Mini App (só com WEBAPP_URL) + agenda diária
        .post_shutdown(_parar_servicos)
        .build()
    )

    # Handlers dos comandos
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancelar", cancelar))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("whois", whois_lookup))
    app.add_handler(CommandHandler("ping_site", ping_site))
    app.add_handler(CommandHandler("encurta", encurtar_url))
    app.add_handler(CommandHandler("qrcode", gerar_qrcode))
    app.add_handler(CommandHandler("baixar", baixar_media))
    app.add_handler(CommandHandler("audio", process_audio))
    app.add_handler(CommandHandler("clima", clima))
    app.add_handler(CommandHandler("imagem", gerar_imagem))
    app.add_handler(CommandHandler("conv_img", converter_imagem))
    app.add_handler(CommandHandler("sortear", sortear))

    # Handler para capturar mensagens quando um comando está aguardando input
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_input_message))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo_message))
    
    # Botão "Recebido" do aviso da agenda: vale para qualquer usuário com acesso (age só no próprio banco).
    # Precisa vir ANTES do handler geral, que só atende o administrador.
    app.add_handler(CallbackQueryHandler(handle_recebido_callback, pattern=r"^rec_[0-9]{1,15}(_[sn])?$"))

    # Handler dos botões inline
    app.add_handler(CallbackQueryHandler(button_handler))
    
    print("✅ Bot iniciado...")
    app.run_polling(
        drop_pending_updates=True,
        allowed_updates=Update.ALL_TYPES,
    )


if __name__ == "__main__":
    main()
