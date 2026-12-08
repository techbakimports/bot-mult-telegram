# bot (Telegram) — Carteira

## Objetivo
Bot Telegram da Carteira de gastos (`main_carteira.py`, token `CARTEIRA_BOT_TOKEN`): multiusuário, usado só pelo Mini App (sem menu por texto no chat) — saldo, gastos, lista de compras com leitura de etiqueta/cupom fiscal por IA, agenda (dívidas a receber, contas fixas), relatório em PDF, aba "Investimentos" (só admin, só leitura) sincronizada de uma planilha no OneDrive.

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
- `webapp.py` — API do Mini App (aiohttp), auth por initData assinado com `CARTEIRA_BOT_TOKEN`
- `agenda.py` — dívidas a receber, contas fixas e aviso diário
- `acesso.py` — controle de quem pode entrar (admin + usuários liberados/cadastro livre)
- `leitor.py` — foto de etiqueta/cupom -> itens via Gemini (validação, limite diário, modelos configuráveis)
- `relatorio.py` — gera o PDF do relatório mensal
- `onedrive.py` — OAuth + sincronização (só leitura) da aba "Investimentos" com uma planilha no OneDrive via Microsoft Graph; token em `onedrive_token.json` (não committado)
- `webapp/` — HTML/CSS/JS do Mini App
- `gastos/` — banco SQLite por usuário (`<user_id>.db`)

## Comandos disponíveis
Só `/start` (abre o Mini App). Todo o resto é pela própria página.

## Regras
- Múltiplos usuários suportados; dados isolados por `user_id` no SQLite (WAL mode)
- **Nunca mexer no banco (`gastos/`) sem necessidade** — já tem gente usando de verdade
- Nunca commitar `.env`
- Chamadas HTTP (`requests.get`) devem usar `run_in_executor` para não bloquear o event loop
- Usar `asyncio.get_running_loop()` (não `get_event_loop()` que é depreciado)
