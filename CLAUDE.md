# bot (Telegram) — Carteira

## Objetivo
Bot Telegram da Carteira de gastos (`main_carteira.py`, token `CARTEIRA_BOT_TOKEN`): multiusuário, usado só pelo Mini App (sem menu por texto no chat) — saldo, gastos, lista de compras com leitura de etiqueta/cupom fiscal por IA, agenda (dívidas a receber, contas fixas), relatório em PDF e a aba "Investimentos", que tem dois modos com a mesma tela:
- **Administrador (planilha):** sincronizada de uma planilha no OneDrive: lê os totais, lança compras (EUA/Brasil) e dividendos direto na planilha e mostra o histórico (compras, vendas, dividendos) com filtros por tipo, mercado, papel e período, além de gráficos (segmentos, valor por papel, dividendos por ano e por papel, aportes por mês).
- **Demais usuários (só no bot):** a pessoa lança compra, venda e dividendo (Brasil e EUA, sem cripto) e os dados ficam em `investimentos/<user_id>.db`, a preço de custo (sem cotação em tempo real). Pode excluir qualquer lançamento pelo histórico (o app recusa se isso deixar uma venda sem papéis). Quem quiser ligar uma planilha ou dashboard externo usa o botão "Falar com o suporte" da própria aba: a mensagem chega ao administrador no Telegram (com botão para abrir a conversa com a pessoa).

As ferramentas que antes viviam nesse mesmo bot (rede, imagem, áudio, clima, sorteio) saíram pra branch `ferramentas` — preservadas lá pra, no futuro, virarem um projeto separado. Não fazem mais parte da `main`.

## Stack
- Python 3.13 + python-telegram-bot 20.3 (async/await)
- Mini App: aiohttp (`webapp.py`) + HTML/CSS/JS puro em `webapp/`
- Imagem: Pillow (prepara fotos pro Gemini)
- PDF: reportlab
- Leitura de etiqueta/cupom por foto: Gemini (IA de visão) via `leitor.py`
- Banco: SQLite com WAL mode (gastos por usuário)

## Dependências
```bash
# Ativar venv primeiro
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
# Versões fixadas no requirements.txt — não usar pacotes sem versão
```

## Comando de execução
```bash
python main_carteira.py
```

## Variáveis de ambiente (.env)
```
BOT_TOKEN=               # obrigatório — token do bot da Carteira (nome mantido de antes da separação dos bots)
GEMINI_API_KEY=          # usada por leitor.py (foto de etiqueta/cupom); sem ela cai no modo manual
GEMINI_MODEL=            # opcional (padrão gemini-3.5-flash-lite); GEMINI_MODEL_RESERVA padrão gemini-3.1-flash-lite
IA_LIMITE_DIA_USUARIO= / IA_LIMITE_DIA_GLOBAL=   # opcionais (padrão 30 e 300 leituras por dia)
TZ_NAME=                 # opcional (ex.: America/Manaus) — fuso do aviso diário da agenda
WEBAPP_URL=              # endereço HTTPS público do Mini App (Caddy na frente); sem ela o Mini App não sobe
WEBAPP_HOST= / WEBAPP_PORT=   # opcionais (padrão 127.0.0.1:8002)
ONEDRIVE_CLIENT_ID= / ONEDRIVE_CLIENT_SECRET=   # app registration no Azure/Microsoft; sem eles a aba Investimentos fica desligada
ONEDRIVE_TENANT=         # opcional (padrão "consumers" = conta pessoal)
ONEDRIVE_FILE_PATH=      # caminho da planilha dentro do OneDrive, ex.: /Planilhas/Dinheiro/Investimentos_Pro.xlsx
```

Em `config.py`:
```
AUTHORIZED_ID=109787324   # ID do administrador (hardcoded)
```

## Estrutura de arquivos
- `main_carteira.py` — entry point: `/start` (abre o Mini App) + callbacks de acesso/agenda; sobe o Mini App (`webapp.py`) e o agendador (`agenda.py`)
- `config.py` — variáveis de ambiente e configurações
- `utils.py` — is_authorized() (admin)
- `wallet.py` — lógica de negócio da carteira (SQLite, WAL mode) usada pelo Mini App
- `webapp.py` — API do Mini App (aiohttp), auth por initData assinado com `CARTEIRA_BOT_TOKEN`. Investimentos dos usuários comuns: `GET /api/inv`, `GET /api/inv/historico`, `GET /api/inv/ptax`, `POST /api/inv/lancar`, `DELETE /api/inv/{id}` (todas recusam o administrador com 403: ele usa as rotas `/api/admin/investimentos/*` da planilha). Suporte: `POST /api/suporte` {mensagem de 5 a 500 caracteres}, no máximo 3 por hora por pessoa (contador em memória), entregue ao administrador por `notificar_suporte` (texto puro, aguardado: se não entregar, a pessoa vê o erro em vez de "enviado")
- `agenda.py` — dívidas a receber, contas fixas e aviso diário
- `acesso.py` — controle de quem pode entrar (admin + usuários liberados/cadastro livre)
- `leitor.py` — foto de etiqueta/cupom -> itens via Gemini (validação, limite diário, modelos configuráveis)
- `relatorio.py` — gera o PDF do relatório mensal
- `onedrive.py` — OAuth + leitura e escrita da planilha de investimentos no OneDrive pela API de workbook do Graph (Excel Online: quem grava é o próprio Excel, nunca editar o .xlsx por fora — já quebrou a planilha); token em `onedrive_token.json` (não committado). Escrever exige a permissão `Files.ReadWrite` (`pode_gravar()`); renovar o token não pode pedir `scope`. As tabelas são lidas até o `TOTAL` (ou o fim da aba) e **linha sem ativo no meio é pulada**, não corta a leitura (quem limpa as células em vez de excluir a linha da tabela deixa uma assim; se ainda tiver valores nas outras colunas, vai um aviso no log)
- `lancamentos.py` — valida e grava compras (Trans_EUA, Trans_BR) e dividendos (Div_EUA) na planilha, com dólar PTAX de venda do Banco Central, uma gravação por vez e "desfazer o último" (log em `lancamentos_log.json`, não committado). Depois de gravar, lê os totais novos **dentro da mesma sessão** (leitura fora dela pode vir de antes da gravação por alguns segundos)
- `historico.py` — lê as abas "Trans EUA", "Trans Brasil", "Dividendos EUA" e "Vendas EUA" (`onedrive.ler_abas`, com o mesmo plano B de baixar o arquivo) e junta compras, vendas e dividendos numa lista só, do mais recente para o mais antigo; os filtros ficam na tela (`webapp/app.js`). Lê as colunas **por posição** a partir do cabeçalho — a aba de dividendos tem um resumo ao lado com cabeçalhos repetidos ("Ativo", "Imposto"), e ler por nome pegaria a tabela errada. Linha vazia no meio de uma tabela é pulada (mesma regra do `onedrive.py`). A venda vem de Trans EUA (a preço médio) e é enriquecida com o valor real da aba Vendas EUA. Cada venda leva também `dividendos`: o que o papel pagou, líquido de imposto, pelas unidades vendidas (proporcional na venda parcial; o pago depois de zerar vai para a última venda), e a tela mostra o lucro ou prejuízo com e sem eles. A rota `GET /api/admin/investimentos/historico` guarda a leitura por 2 min e descarta ao gravar ou sincronizar. Cripto não entra (a planilha não tem tabela de movimentos dela)
- `invest.py` — investimentos dos usuários comuns (não o administrador), em `investimentos/<user_id>.db` (SQLite, WAL, tabela `movimentos`; pasta **separada** de `gastos/`, que não é tocada). Tipos: compra, venda e dividendo, Brasil (`BR`) e EUA. Valida com as funções de `lancamentos.py` (números pt-BR, ticker, data não futura, total ≈ preço × quantidade, dólar PTAX do Banco Central, buscado **antes** de abrir a transação). As contas são as da planilha: preço médio ponderado, a venda sai pelo preço médio, nos EUA o custo em reais usa o dólar de cada compra e o resultado em reais é a venda × dólar da venda − custo em reais. `lancar` e `excluir` rodam em `BEGIN IMMEDIATE` e **simulam o conjunto novo inteiro** (por data e id): lançamento com data antiga ou exclusão que deixe uma venda sem papéis é recusado (`ErroValidacao`). Teto de 5.000 movimentos por pessoa; só cria o arquivo no primeiro lançamento. Devolve a carteira (`ler_carteira`) no mesmo formato de `onedrive.ler_dados` (+ `modo: "app"`, `proventos_br`) e o histórico (`ler_historico`) no formato de `historico.interpretar` (+ `id`, `custo`, `resultado`, `resultado_brl`, `dividendos`), para a tela ser a mesma. Conferido contra a planilha real (carteira, preço médio, dólar médio, resultado das vendas e dividendos por venda batem)
- `dev_webapp.py` — pré-visualização local do Mini App com dados falsos (planilha em memória no lugar do OneDrive, investimentos de exemplo no perfil `ativo`, perfil `vazio`, bot falso para o suporte; não toca `gastos/`, `investimentos/` nem o OneDrive)
- `webapp/` — HTML/CSS/JS do Mini App. Os gráficos da aba Investimentos (botão "📊 Gráficos") são calculados no navegador, sem rota nova: segmentos e valor por papel saem do portfólio já carregado (`estado.inv`); dividendos e aportes, do histórico (`/api/admin/investimentos/historico`). Conferidos contra as contas da própria planilha (segmentos = SUMIF por segmento, dividendos por ano e por papel)
- `gastos/` — banco SQLite por usuário (`<user_id>.db`)

## Comandos disponíveis
Só `/start` (abre o Mini App). Todo o resto é pela própria página.

## Regras
- Múltiplos usuários suportados; dados isolados por `user_id` no SQLite (WAL mode)
- **Nunca mexer no banco (`gastos/`) sem necessidade** — já tem gente usando de verdade. Dado novo por usuário vai para uma pasta/arquivo novo (como `investimentos/`), não para dentro dos bancos de `gastos/`
- Nunca commitar `.env`
- Chamadas HTTP (`requests.get`) devem usar `run_in_executor` para não bloquear o event loop
- Usar `asyncio.get_running_loop()` (não `get_event_loop()` que é depreciado)
