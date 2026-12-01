"""
Pré-visualização LOCAL do Mini App, sem Telegram e sem tocar nos seus dados reais.

Uso:  python dev_webapp.py [perfil]   →  abra http://127.0.0.1:8765 no navegador
  perfil: admin (padrão) | ativo | sem_acesso | pendente | negado
  Ex.: `python dev_webapp.py sem_acesso` mostra a tela de login para quem ainda não tem acesso.

- Usa uma pasta temporária com dados de exemplo (a pasta `gastos/` não é lida nem alterada).
- A identidade é simulada SÓ neste script; o webapp.py de produção continua exigindo o
  initData assinado pelo Telegram.
- Escuta apenas em 127.0.0.1.
"""
import random
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

from aiohttp import web

import acesso
import agenda
import wallet
import webapp

HOST, PORT = "127.0.0.1", 8765
PERFIS = {"admin": 1, "ativo": 2, "sem_acesso": 3, "pendente": 4, "negado": 5}
NOMES = {1: "Admin Teste", 2: "Bia Souza", 3: "Visitante Novo", 4: "Carlos Pendente", 5: "Dani Recusada"}


def semear_gastos(user_id: int, saldo: float, semente: int) -> None:
    rnd = random.Random(semente)
    hoje = date.today()
    cats = list(wallet.CATEGORIAS)
    descricoes = ["Mercado", "Uber", "Farmácia", "Cinema", "Aluguel", "", "Padaria", "Lista: arroz, feijão, café"]
    with wallet._get_conn(user_id) as conn:
        conn.execute("UPDATE saldo SET valor = ? WHERE id = 1", (saldo,))
        for atras in range(6):
            mes, ano = hoje.month - atras, hoje.year
            while mes < 1:
                mes += 12
                ano -= 1
            for _ in range(rnd.randint(8, 22)):
                dia = rnd.randint(1, 28)
                if (ano, mes) == (hoje.year, hoje.month):
                    dia = rnd.randint(1, max(1, hoje.day))
                conn.execute(
                    "INSERT INTO gastos (categoria, valor, descricao, data) VALUES (?, ?, ?, ?)",
                    (rnd.choice(cats), round(rnd.uniform(8, 320), 2), rnd.choice(descricoes),
                     f"{ano}-{mes:02d}-{dia:02d}"),
                )
        conn.execute(
            "INSERT INTO gastos (categoria, valor, descricao, data) VALUES ('outros', 1.99, ?, ?)",
            ("<b>teste</b><img src=x onerror=alert(1)>", hoje.isoformat()),
        )
        conn.execute("INSERT INTO lista_compras (nome, valor_unit, quantidade, subtotal) VALUES ('Feijão', 8.5, 2, 17)")
        conn.execute("INSERT INTO lista_compras (nome, valor_unit, quantidade, subtotal) VALUES ('Café 500g', 17.9, 1, 17.9)")


def semear() -> None:
    wallet.GASTOS_DIR = Path(tempfile.mkdtemp(prefix="gastos_dev_"))
    acesso.ADMIN_ID = PERFIS["admin"]
    semear_gastos(PERFIS["admin"], 2380.55, 7)
    # Agenda de exemplo: uma dívida com parcelas atrasadas, uma que vence hoje e duas contas fixas
    hoje = date.today()
    agenda.criar_divida(PERFIS["admin"], "Carlos Silva", "empréstimo", 250, 6, (hoje - timedelta(days=40)).isoformat(), hoje)
    agenda.criar_divida(PERFIS["admin"], "Maria", "curso de inglês", 90, 3, hoje.isoformat(), hoje)
    agenda.criar_fixa(PERFIS["admin"], "Aluguel", "moradia", 1200, 5, hoje)
    agenda.criar_fixa(PERFIS["admin"], "Netflix", "lazer", 39.90, 18, hoje)
    semear_gastos(PERFIS["ativo"], 640.00, 11)
    acesso.definir(PERFIS["ativo"], "ativo", NOMES[2])
    acesso.definir(PERFIS["pendente"], "pendente", NOMES[4])
    acesso.definir(PERFIS["negado"], "negado", NOMES[5])


if __name__ == "__main__":
    perfil = sys.argv[1] if len(sys.argv) > 1 else "admin"
    if perfil not in PERFIS:
        sys.exit(f"Perfil inválido. Use um de: {', '.join(PERFIS)}")
    semear()
    uid = PERFIS[perfil]
    app = webapp.build_app(authenticate=lambda request: {"id": uid, "first_name": NOMES[uid]})
    print(f"Pré-visualização como '{perfil}' em http://{HOST}:{PORT}  (Ctrl+C para sair)")
    web.run_app(app, host=HOST, port=PORT, print=None, access_log=None)
