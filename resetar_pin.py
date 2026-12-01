"""
Apaga o PIN de um usuário do Mini App (recuperação quando alguém esqueceu o PIN).

Uso (no servidor, dentro da pasta do bot, com o ambiente virtual):
    .venv/bin/python resetar_pin.py <user_id>

Depois disso, no próximo acesso o administrador cria um PIN novo (o PIN dele é obrigatório)
e os demais usuários ficam sem PIN até criarem outro. Não há reset pelo chat de propósito:
quem pegasse o seu celular desbloqueado poderia apagar o PIN e entrar.
"""
import sys

import acesso


def main() -> int:
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        print(__doc__)
        return 2
    user_id = int(sys.argv[1])
    if acesso.remover_pin(user_id):
        print(f"PIN do usuário {user_id} apagado.")
        return 0
    print(f"O usuário {user_id} não tinha PIN.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
