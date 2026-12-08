"""
Configurações do Bot Telegram
"""
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Token do bot da Carteira (Mini App). Continua lendo BOT_TOKEN (nome de antes
# da separação dos bots) porque o .env do servidor já usa essa variável.
CARTEIRA_BOT_TOKEN = os.getenv("BOT_TOKEN")

# ID do usuário autorizado
AUTHORIZED_ID = 109787324

# Leitura de etiquetas por foto com IA de visão (Gemini). Sem a chave, a foto cai no modo manual.
# O modelo é configurável de propósito: modelos são descontinuados (isso já derrubou o news-app).
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
GEMINI_MODEL_RESERVA = os.getenv("GEMINI_MODEL_RESERVA", "gemini-3.1-flash-lite").strip()
IA_LIMITE_DIA_USUARIO = int(os.getenv("IA_LIMITE_DIA_USUARIO", "30"))   # leituras por pessoa por dia
IA_LIMITE_DIA_GLOBAL = int(os.getenv("IA_LIMITE_DIA_GLOBAL", "300"))    # leituras no total por dia

# Fuso do aviso diário da agenda (ex.: America/Manaus). Vazio = horário local do servidor.
TZ_NAME = os.getenv("TZ_NAME", "").strip()

# Mini App (dashboard da carteira). Só é ativado se WEBAPP_URL estiver definida.
# WEBAPP_URL = endereço HTTPS público (via Caddy) que o Telegram abre, ex: https://carteira.exemplo.com.br
# O servidor interno escuta só em 127.0.0.1; o Caddy faz o proxy para ele.
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
WEBAPP_HOST = os.getenv("WEBAPP_HOST", "127.0.0.1")
WEBAPP_PORT = int(os.getenv("WEBAPP_PORT", "8002"))

# Aba "Investimentos" (admin): sincroniza com uma planilha no OneDrive via Microsoft Graph.
# Sem ONEDRIVE_CLIENT_ID/SECRET a aba fica desligada. ONEDRIVE_TENANT "consumers" = conta pessoal.
ONEDRIVE_CLIENT_ID = os.getenv("ONEDRIVE_CLIENT_ID", "").strip()
ONEDRIVE_CLIENT_SECRET = os.getenv("ONEDRIVE_CLIENT_SECRET", "").strip()
ONEDRIVE_TENANT = os.getenv("ONEDRIVE_TENANT", "consumers").strip()
ONEDRIVE_FILE_PATH = os.getenv("ONEDRIVE_FILE_PATH", "").strip()
