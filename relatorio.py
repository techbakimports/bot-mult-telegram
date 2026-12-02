"""
Relatório mensal da carteira em PDF, montado a partir de wallet.dashboard_data (mesmos números
que a aba Resumo do Mini App mostra). Só texto/tabelas nesta versão, sem gráficos.
"""
import io
import re

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

import wallet

_CINZA = colors.HexColor("#6b7280")
_LINHA = colors.HexColor("#e5e7eb")


def _sem_emoji(rotulo: str) -> str:
    """Tira o emoji na frente do rótulo da categoria (ex.: '🍔 Alimentação' -> 'Alimentação').

    As fontes padrão do reportlab não têm glifo de emoji; mantém só o texto em latim acentuado,
    que a codificação WinAnsi já cobre.
    """
    return re.sub(r"^\W+", "", rotulo).strip() or rotulo


def gerar_pdf(user_id: int, mes: int, ano: int) -> bytes:
    """Monta o PDF do relatório mensal. Bloqueante (rodar em executor)."""
    d = wallet.dashboard_data(user_id, mes, ano)

    estilos = getSampleStyleSheet()
    titulo = ParagraphStyle("TituloRelatorio", parent=estilos["Title"], fontSize=18, spaceAfter=4)
    subtitulo = ParagraphStyle("SubtituloRelatorio", parent=estilos["Normal"], textColor=_CINZA, spaceAfter=14)
    secao = ParagraphStyle("SecaoRelatorio", parent=estilos["Heading2"], spaceBefore=16, spaceAfter=6)
    rodape = ParagraphStyle("RodapeRelatorio", parent=estilos["Normal"], fontSize=8, textColor=_CINZA)

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        topMargin=18 * mm, bottomMargin=16 * mm, leftMargin=18 * mm, rightMargin=18 * mm,
    )
    partes = [
        Paragraph("Carteira — Relatório mensal", titulo),
        Paragraph(d["mes_nome"], subtitulo),
    ]

    resumo = Table(
        [
            ["Saldo atual", wallet._fmt(d["saldo"])],
            ["Gasto no mês", wallet._fmt(d["total_mes"])],
            ["Gasto no mês anterior", wallet._fmt(d["total_mes_anterior"])],
        ],
        colWidths=[90 * mm, 60 * mm],
    )
    resumo.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("LINEBELOW", (0, 0), (-1, -2), 0.5, _LINHA),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
    ]))
    partes.append(resumo)

    if d["categorias"]:
        partes.append(Paragraph("Gastos por categoria", secao))
        linhas = [["Categoria", "Total", "% do mês"]]
        for c in d["categorias"]:
            pct = (c["total"] / d["total_mes"] * 100) if d["total_mes"] else 0
            linhas.append([_sem_emoji(c["rotulo"]), wallet._fmt(c["total"]), f"{pct:.0f}%"])
        tabela = Table(linhas, colWidths=[80 * mm, 45 * mm, 25 * mm])
        tabela.setStyle(TableStyle([
            ("FONTSIZE", (0, 0), (-1, -1), 9.5),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("LINEBELOW", (0, 0), (-1, 0), 0.75, colors.black),
            ("LINEBELOW", (0, 1), (-1, -1), 0.5, _LINHA),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ]))
        partes.append(tabela)

    if d["historico"]:
        partes.append(Paragraph("Últimos 6 meses", secao))
        linhas = [["Mês", "Total"]]
        for h in d["historico"]:
            linhas.append([f"{h['rotulo']}/{h['ano']}", wallet._fmt(h["total"])])
        tabela = Table(linhas, colWidths=[80 * mm, 70 * mm])
        tabela.setStyle(TableStyle([
            ("FONTSIZE", (0, 0), (-1, -1), 9.5),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("LINEBELOW", (0, 0), (-1, 0), 0.75, colors.black),
            ("LINEBELOW", (0, 1), (-1, -1), 0.5, _LINHA),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ]))
        partes.append(tabela)

    partes.append(Paragraph(f"Lançamentos ({d['num_gastos']})", secao))
    if d["gastos"]:
        linhas = [["Data", "Categoria", "Descrição", "Valor"]]
        for g in d["gastos"]:
            data_br = g["data"][8:10] + "/" + g["data"][5:7]
            linhas.append([data_br, _sem_emoji(g["rotulo"]), g["descricao"] or "—", wallet._fmt(g["valor"])])
        tabela = Table(linhas, colWidths=[18 * mm, 42 * mm, 65 * mm, 25 * mm], repeatRows=1)
        tabela.setStyle(TableStyle([
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("LINEBELOW", (0, 0), (-1, 0), 0.75, colors.black),
            ("LINEBELOW", (0, 1), (-1, -1), 0.4, _LINHA),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5),
            ("ALIGN", (3, 0), (3, -1), "RIGHT"),
        ]))
        partes.append(tabela)
    else:
        partes.append(Paragraph("Nenhum lançamento neste mês.", estilos["Normal"]))

    partes.append(Spacer(1, 10 * mm))
    partes.append(Paragraph("Gerado pelo Mini App da Carteira.", rodape))

    doc.build(partes)
    return buffer.getvalue()
