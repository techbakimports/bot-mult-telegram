"""
Pré-visualização LOCAL do Mini App, sem Telegram e sem tocar nos seus dados reais.

Uso:  python dev_webapp.py   →  abra http://127.0.0.1:8765 no navegador

- Usa um banco temporário com gastos de exemplo (a pasta `gastos/` não é lida nem alterada).
- A autenticação é substituída por um usuário falso SÓ neste script; o webapp.py de
  produção continua exigindo o initData assinado pelo Telegram.
- Escuta apenas em 127.0.0.1.
"""
import random
import tempfile
from datetime import date
from pathlib import Path

from aiohttp import web

import wallet
import webapp

HOST, PORT = "127.0.0.1", 8765
USER_ID = 1


def semear() -> None:
    wallet.GASTOS_DIR = Path(tempfile.mkdtemp(prefix="gastos_dev_"))
    rnd = random.Random(7)
    hoje = date.today()
    cats = list(wallet.CATEGORIAS)
    descricoes = ["Mercado", "Uber", "Farmácia", "Cinema", "Aluguel", "", "Padaria", "Lista: arroz, feijão, café"]
    with wallet._get_conn(USER_ID) as conn:
        conn.execute("UPDATE saldo SET valor = 2380.55 WHERE id = 1")
        for atras in range(6):
            mes = hoje.month - atras
            ano = hoje.year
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
        # Texto com HTML para provar que a página não o interpreta
        conn.execute(
            "INSERT INTO gastos (categoria, valor, descricao, data) VALUES ('outros', 1.99, ?, ?)",
            ("<b>teste</b><img src=x onerror=alert(1)>", hoje.isoformat()),
        )


if __name__ == "__main__":
    semear()
    app = webapp.build_app(authenticate=lambda request: {"id": USER_ID})
    print(f"Pré-visualização em http://{HOST}:{PORT}  (Ctrl+C para sair)")
    web.run_app(app, host=HOST, port=PORT, print=None, access_log=None)
