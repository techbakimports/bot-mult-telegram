"""
Pré-visualização LOCAL do Mini App, sem Telegram e sem tocar nos seus dados reais.

Uso:  python dev_webapp.py [perfil]   →  abra http://127.0.0.1:8765 no navegador
  perfil: admin (padrão) | ativo | vazio | sem_acesso | pendente | negado
  Ex.: `python dev_webapp.py sem_acesso` mostra a tela de login para quem ainda não tem acesso.
  `ativo` tem investimentos de exemplo guardados no bot; `vazio` é um usuário novo, sem nada.
  DEV_SUPORTE_FALHA=1 faz o envio ao suporte falhar, para ver o aviso de erro.

- Usa uma pasta temporária com dados de exemplo (as pastas `gastos/` e `investimentos/` não são lidas nem alteradas).
- A identidade é simulada SÓ neste script; o webapp.py de produção continua exigindo o
  initData assinado pelo Telegram.
- Escuta apenas em 127.0.0.1.
"""
import os
import random
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

from aiohttp import web

import acesso
import agenda
import invest
import lancamentos
import onedrive
import wallet
import webapp

HOST, PORT = "127.0.0.1", 8765
PERFIS = {"admin": 1, "ativo": 2, "sem_acesso": 3, "pendente": 4, "negado": 5, "vazio": 6}
NOMES = {1: "Admin Teste", 2: "Bia Souza", 3: "Visitante Novo", 4: "Carlos Pendente", 5: "Dani Recusada",
         6: "Eli Iniciante"}


class BotFalso:
    """No lugar do bot do Telegram: o aviso de suporte vai para o terminal em vez de chegar ao administrador."""

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):
        if os.environ.get("DEV_SUPORTE_FALHA"):
            raise RuntimeError("falha simulada")
        botao = reply_markup.inline_keyboard[0][0].url if reply_markup else None
        print(f"[suporte → {chat_id}] {text!r} (botão: {botao})", flush=True)


def semear_investimentos(user_id: int) -> None:
    """Carteira de exemplo guardada no bot: compras, uma venda parcial e proventos nos dois mercados."""
    hoje = date.today()

    def dia(atras: int) -> str:
        return (hoje - timedelta(days=atras)).isoformat()

    L = [
        {"tipo": "compra_eua", "ativo": "VICI", "classe": "REIT", "segmento": "Cassino", "data": dia(400),
         "preco": 28.8, "qtd": 10, "dolar": 5.3},
        {"tipo": "compra_eua", "ativo": "VICI", "data": dia(100), "preco": 30.5, "qtd": 5, "dolar": 5.5},
        {"tipo": "compra_eua", "ativo": "O", "classe": "REIT", "segmento": "Aluguel", "data": dia(60),
         "preco": 55.2, "qtd": 4, "dolar": 5.4},
        {"tipo": "compra_eua", "ativo": "JEPI", "classe": "ETF", "segmento": "Renda", "data": dia(30),
         "preco": 56.1, "qtd": 3.5, "dolar": 5.35},
        {"tipo": "venda_eua", "ativo": "VICI", "data": dia(20), "preco": 33, "qtd": 5, "dolar": 5.2},
        {"tipo": "dividendo_eua", "ativo": "VICI", "data": dia(300), "dividendo": 4.2, "imposto": 1.26},
        {"tipo": "dividendo_eua", "ativo": "VICI", "data": dia(210), "dividendo": 4.4, "imposto": 1.32},
        {"tipo": "dividendo_eua", "ativo": "O", "data": dia(25), "dividendo": 1.05, "imposto": 0.31},
        {"tipo": "compra_br", "ativo": "HGLG11", "classe": "FII", "segmento": "Logística", "data": dia(150),
         "preco": 160.5, "qtd": 3},
        {"tipo": "compra_br", "ativo": "XPML11", "classe": "FII", "segmento": "Shoppings", "data": dia(90),
         "preco": 104.96, "qtd": 10},
        {"tipo": "compra_br", "ativo": "PETR4", "classe": "AÇÃO", "segmento": "Energia", "data": dia(40),
         "preco": 38.2, "qtd": 20},
        {"tipo": "venda_br", "ativo": "XPML11", "data": dia(15), "preco": 109.5, "qtd": 4},
        {"tipo": "dividendo_br", "ativo": "HGLG11", "data": dia(120), "dividendo": 3.1},
        {"tipo": "dividendo_br", "ativo": "HGLG11", "data": dia(60), "dividendo": 3.45},
        {"tipo": "dividendo_br", "ativo": "PETR4", "data": dia(10), "dividendo": 12.8, "imposto": 0},
    ]
    for dados in L:
        invest.lancar(user_id, dados)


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


class PlanilhaFalsa:
    """Planilha de investimentos em memória no lugar do OneDrive: só para ver a tela de lançamentos.

    Faz o papel de onedrive.Sessao / onedrive.ler_dados / onedrive.sincronizar (o OneDrive real não é tocado).
    """
    tabelas = {
        "Trans_EUA": [
            ["CCI", "REIT", "Infraestrutura", 46240, 74.9158, 0.81676228, 61.19, 5.1017, 312.173023, "Compra"],
            ["VICI", "REIT", "Cassino", 46100, 28.8, 10, 288.0, 5.3, 1526.4, "Compra"],
            ["DX", "REIT", "Hipotecas", 46000, 12.79, 24.75832, 316.62, 5.24, 1659.61, "Compra"],
            ["DX", "REIT", "Hipotecas", 46168, 12.788428, -24.75832, -316.62, 5.241651, -1659.611564, "Venda"],
        ],
        "Trans_BR": [
            ["FGAA11", "FII", "Agro", 45779, 8.9, 14, 124.6],
            ["XPML11", "FII", "Shoppings", 45800, 104.96, 19, 1994.24],
        ],
        "Div_EUA": [["EPR", "Cassino", 45945, 0.89, 2.95], ["VICI", "Cassino", 45950, 0.3, 1.0]],
    }
    # Aba "Vendas EUA": o valor realmente recebido em cada venda (a de DX acima)
    vendas = [[46168, "DX", 24.75833651, 12.8414, 317.93, 316.62, 1.31, 5.0211, 1596.358323, 1659.611564, -63.253241]]

    @classmethod
    def ler_abas(cls, nomes):
        """Faz o papel de onedrive.ler_abas com o MESMO desenho das abas reais (título, cabeçalho na linha 5,
        TOTAL colado e, na de dividendos, uma tabela de resumo ao lado com cabeçalhos repetidos)."""
        def aba(cabecalho, linhas, total=None, lado=None):
            rows = [(None,), (None, "TÍTULO DA ABA"), (None, "subtítulo"), (None,), (None,) + tuple(cabecalho)]
            for i, l in enumerate(linhas):
                rows.append((None,) + tuple(l) + (lado[i] if lado and i < len(lado) else ()))
            if total:
                rows.append((None,) + tuple(total))
            return onedrive._Grade(rows)

        # histórico longo para ver a paginação: 50 compras de um FII no Brasil (só na leitura do histórico)
        extra = [["HGLG11", "FII", "Logística", 45800 + 3 * i, 150 + i / 10, 1, 150 + i / 10] for i in range(50)]
        div = cls.tabelas["Div_EUA"]
        lado = [(None, None, "EPR", "Cassino", 1)] + [(None, None, None, None, None)] * (len(div) - 1)
        cab_lado = (None, None, "Ativo", "Segmento", "Pagamentos")
        grades = {
            "Trans EUA": aba(("Ativo", "Tipo", "Segmento", "Data", "Preco", "Qtd", "Total", "Dólar (R$)", "Total (R$)",
                              "Operação"), cls.tabelas["Trans_EUA"]),
            "Trans Brasil": aba(("Ativo", "Tipo", "Segmento", "Data", "Preco", "Qtd", "Total"),
                                cls.tabelas["Trans_BR"] + extra),
            "Dividendos EUA": aba(("Ativo", "Segmento", "Data", "Imposto", "Dividendo") + cab_lado, div,
                                  total=("TOTAL", f"{len(div)} pgtos", None,
                                         sum(l[3] for l in div), sum(l[4] for l in div)), lado=lado),
            "Vendas EUA": aba(("Data", "Ativo", "Qtd", "Preço Venda (US$)", "Venda (US$)", "Custo (US$)",
                               "Resultado (US$)", "Dólar Venda (R$)", "Venda (R$)", "Custo (R$)", "Resultado (R$)"),
                              cls.vendas, total=("TOTAL", None, None, None, 317.93)),
        }
        return {n: grades[n] for n in nomes}

    class Sessao:
        id = "falsa"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def tabela_dados(self, tabela):
            return {"values": [list(l) for l in PlanilhaFalsa.tabelas[tabela]]}

        def tabela_adicionar(self, tabela, valores):
            linha = list(valores)
            if tabela == "Trans_EUA" and linha[8] is None:   # coluna calculada pelo Excel
                linha[8] = round(linha[6] * linha[7], 6)
            PlanilhaFalsa.tabelas[tabela].append(linha)
            return {"index": len(PlanilhaFalsa.tabelas[tabela]) - 1, "values": [linha]}

        def tabela_remover(self, tabela, indice):
            del PlanilhaFalsa.tabelas[tabela][indice]

    @classmethod
    def ler_dados(cls, sessao=None):
        def portfolio(tabela, total_col):
            por_ativo = {}
            for l in cls.tabelas[tabela]:
                if l[-1] == "Venda":   # papel vendido: sai do portfólio
                    por_ativo.pop(l[0], None)
                    continue
                a = por_ativo.setdefault(l[0], {"ativo": l[0], "tipo": l[1], "segmento": l[2], "total": 0.0, "qtd": 0.0,
                                                "preco_medio": 0.0, "dolar_medio": 0.0})
                a["total"] += l[total_col]
                a["qtd"] += l[5]
            soma = sum(a["total"] for a in por_ativo.values()) or 1
            for a in por_ativo.values():
                a["pct"] = a["total"] / soma
                a["preco_medio"] = a["total"] / a["qtd"] if a["qtd"] else 0.0
            return list(por_ativo.values())

        eua, br = portfolio("Trans_EUA", 6), portfolio("Trans_BR", 6)
        total_eua = sum(a["total"] for a in eua)
        total_br = sum(a["total"] for a in br)
        div = cls.tabelas["Div_EUA"]
        return {
            "total_geral": total_eua + total_br + 4029.28,
            "carteira_eua": {"total": total_eua, "descricao": "REITs & BONDs"},
            "carteira_brasil": {"total": total_br, "descricao": "FIIs & ações"},
            "dividendos_eua": {"total": sum(l[4] for l in div), "descricao": f"{len(div)} pgtos"},
            "carteira_cripto": {"total": 4029.28, "descricao": "Cripto"},
            "imposto_eua": {"total": sum(l[3] for l in div), "descricao": ""},
            "portfolio_eua": eua, "portfolio_brasil": br,
            "cripto": [{"linha": 6, "ativo": "BTC", "nome": "Bitcoin", "investido": 3000.0, "atual": 4029.28,
                        "lucro": 1029.28, "rentabilidade": 0.34}],
            "atualizado_em": "2026-12-09T12:00:00+00:00",
        }

    @classmethod
    async def sincronizar(cls):
        return cls.ler_dados()


def usar_planilha_falsa() -> dict:
    """Troca o OneDrive por PlanilhaFalsa (e o log do 'desfazer' por um arquivo temporário)."""
    onedrive.configurado = lambda: True
    onedrive.conectado = lambda: True
    onedrive.pode_gravar = lambda: True
    onedrive.Sessao = PlanilhaFalsa.Sessao
    onedrive.ler_dados = PlanilhaFalsa.ler_dados
    onedrive.ler_abas = PlanilhaFalsa.ler_abas
    onedrive.sincronizar = PlanilhaFalsa.sincronizar
    lancamentos.LOG_FILE = Path(tempfile.mkdtemp(prefix="lanc_dev_")) / "lancamentos_log.json"
    return PlanilhaFalsa.ler_dados()


def semear() -> None:
    wallet.GASTOS_DIR = Path(tempfile.mkdtemp(prefix="gastos_dev_"))
    invest.DIR = Path(tempfile.mkdtemp(prefix="invest_dev_"))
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
    semear_investimentos(PERFIS["ativo"])
    acesso.definir(PERFIS["vazio"], "ativo", NOMES[6])
    acesso.definir(PERFIS["pendente"], "pendente", NOMES[4])
    acesso.definir(PERFIS["negado"], "negado", NOMES[5])


if __name__ == "__main__":
    perfil = sys.argv[1] if len(sys.argv) > 1 else "admin"
    if perfil not in PERFIS:
        sys.exit(f"Perfil inválido. Use um de: {', '.join(PERFIS)}")
    semear()
    uid = PERFIS[perfil]
    app = webapp.build_app(
        authenticate=lambda request: {"id": uid, "first_name": NOMES[uid]},
        bot=BotFalso(),
        investimentos=usar_planilha_falsa(),
    )
    print(f"Pré-visualização como '{perfil}' em http://{HOST}:{PORT}  (Ctrl+C para sair)")
    web.run_app(app, host=HOST, port=PORT, print=None, access_log=None)
