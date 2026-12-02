# bot (Telegram)

## Objetivo
Dois bots Telegram separados, no mesmo projeto/servidor:
- **Bot de ferramentas** (`main.py`, token `BOT_TOKEN`): rede, geração de imagens, conversão de áudio/imagem, clima, sorteio. Só o `AUTHORIZED_ID` usa.
- **Bot da Carteira** (`main_carteira.py`, token `CARTEIRA_BOT_TOKEN`): carteira de gastos multiusuário, só pelo Mini App (sem menu por texto no chat).

## Stack
- Python 3.13 + python-telegram-bot 20.3 (async/await)
- Áudio: pydub, audioop-lts
- Imagem: Pillow, qrcode
- Leitura de etiquetas por foto: Gemini (IA de visão) via `leitor.py` — substituiu o EasyOCR/PyTorch (removidos)
- Banco: SQLite com WAL mode (gastos por usuário)
- APIs externas: Pollinations AI, Open-Meteo / OpenWeatherMap, is.gd

## Dependências
```bash
# Ativar venv primeiro
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
# Requer ffmpeg instalado no sistema (para pydub)
# Versões fixadas no requirements.txt — não usar pacotes sem versão
```

## Comando de execução
```bash
python main.py            # bot de ferramentas
python main_carteira.py   # bot da carteira (processo separado, token separado)
```

## Variáveis de ambiente (.env)
```
BOT_TOKEN=               # obrigatório — bot de ferramentas
CARTEIRA_BOT_TOKEN=      # obrigatório pra rodar main_carteira.py — bot só da carteira
CARTEIRA_BOT_USERNAME=   # opcional, sem @ — usado pelo /start do bot de ferramentas pra indicar o bot da carteira
GEMINI_API_KEY=     # usada por leitor.py (foto de etiqueta/cupom); sem ela cai no modo manual
GEMINI_MODEL=       # opcional (padrão gemini-3.5-flash-lite); GEMINI_MODEL_RESERVA padrão gemini-3.1-flash-lite
IA_LIMITE_DIA_USUARIO= / IA_LIMITE_DIA_GLOBAL=   # opcionais (padrão 30 e 300 leituras por dia)
WEBAPP_URL=          # Mini App da carteira; validado contra CARTEIRA_BOT_TOKEN (não BOT_TOKEN)
```

Em `config.py`:
```
AUTHORIZED_ID=109787324   # ID do usuário autorizado (hardcoded)
OPENAI_API_KEY=           # opcional (DALL-E 3)
OPENWEATHER_API_KEY=      # opcional (clima premium)
```

## Estrutura de arquivos
- `main.py` — bot de ferramentas: registra handlers (/start, /cancelar, etc.), inicia polling
- `main_carteira.py` — bot da carteira: só `/start` (abre o Mini App) + callbacks de acesso/agenda; sobe o Mini App (`webapp.py`) e o agendador (`agenda.py`)
- `config.py` — variáveis de ambiente e configurações
- `utils.py` — is_authorized() e is_valid_host() (validação de segurança)
- `handlers.py` — status VPS, whois (async), ping (com validação de host)
- `tools.py` — encurtar URL, QR code, áudio, clima, imagens (requests via run_in_executor)
- `button_handler.py` — menu inline e callbacks do bot de ferramentas
- `wallet.py` — lógica de negócio da carteira (SQLite, WAL mode) usada pelo Mini App; sem UI de chat
- `webapp.py` — API do Mini App da carteira (aiohttp), auth por initData assinado com `CARTEIRA_BOT_TOKEN`
- `agenda.py` — dívidas a receber, contas fixas e aviso diário da carteira
- `acesso.py` — controle de quem pode entrar na carteira (admin + usuários liberados)
- `leitor.py` — foto de etiqueta/cupom -> itens via Gemini (validação, limite diário, modelos configuráveis)
- `relatorio.py` — gera o PDF do relatório mensal da carteira
- `gastos/` — banco SQLite por usuário (`<user_id>.db`)

## Comandos disponíveis
- Bot de ferramentas: `/start` `/cancelar` `/status` `/whois` `/ping_site` `/encurta` `/qrcode` `/audio` `/clima` `/imagem` `/conv_img` `/sortear`
- Bot da carteira: só `/start` (abre o Mini App); todo o resto é pela própria página

## Regras
- Limite de upload Telegram: 50MB — não remover a validação de tamanho
- ffmpeg precisa estar no PATH do sistema
- Múltiplos usuários suportados; dados isolados por `user_id` no SQLite (WAL mode)
- Nunca commitar `.env`
- Chamadas HTTP (`requests.get`) devem usar `run_in_executor` para não bloquear o event loop
- Usar `asyncio.get_running_loop()` (não `get_event_loop()` que é depreciado)
- Sempre inicializar `tmpdir = None` antes de blocos try que criam diretórios temporários
- Validar inputs de rede (domínios/IPs) com `is_valid_host()` antes de passar a subprocess
