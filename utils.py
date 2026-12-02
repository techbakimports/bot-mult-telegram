"""
Funções utilitárias do bot
"""
from telegram import Update
from config import AUTHORIZED_ID


def is_authorized(update: Update) -> bool:
    """Verifica se o usuário está autorizado"""
    user = update.effective_user
    if user is None or user.id != AUTHORIZED_ID:
        return False
    return True
