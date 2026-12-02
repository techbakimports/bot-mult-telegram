# bot (Telegram)

## Objetivo
Bot Telegram Python multifuncional: ferramentas de rede, geração de imagens, conversão de áudio/imagem, clima, carteira de gastos com OCR.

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
python main.py
```

## Variáveis de ambiente (.env)
```
BOT_TOKEN=          # obrigatório
GEMINI_API_KEY=     # usada por leitor.py (foto de etiqueta); sem ela cai no modo manual
GEMINI_MODEL=       # opcional (padrão gemini-3.5-flash-lite); GEMINI_MODEL_RESERVA padrão gemini-3.1-flash-lite
IA_LIMITE_DIA_USUARIO= / IA_LIMITE_DIA_GLOBAL=   # opcionais (padrão 30 e 300 leituras por dia)
```

Em `config.py`:
```
AUTHORIZED_ID=109787324   # ID do usuário autorizado (hardcoded)
OPENAI_API_KEY=           # opcional (DALL-E 3)
OPENWEATHER_API_KEY=      # opcional (clima premium)
```

## Estrutura de arquivos
- `main.py` — inicializa bot, registra handlers (/start, /cancelar, etc.), inicia polling
- `config.py` — variáveis de ambiente e configurações
- `utils.py` — is_authorized() e is_valid_host() (validação de segurança)
- `handlers.py` — status VPS, whois (async), ping (com validação de host)
- `tools.py` — encurtar URL, QR code, áudio, clima, imagens (requests via run_in_executor)
- `button_handler.py` — menu inline e callbacks
- `wallet.py` — carteira de gastos com SQLite (WAL mode)
- `leitor.py` — foto de etiqueta -> nome e preço via Gemini (validação, limite diário, modelos configuráveis)
- `gastos/` — banco SQLite por usuário (`<user_id>.db`)

## Comandos disponíveis no bot
`/start` `/cancelar` `/status` `/whois` `/ping_site` `/encurta` `/qrcode` `/audio` `/clima` `/imagem` `/conv_img` + sistema de carteira

## Regras
- Limite de upload Telegram: 50MB — não remover a validação de tamanho
- ffmpeg precisa estar no PATH do sistema
- Múltiplos usuários suportados; dados isolados por `user_id` no SQLite (WAL mode)
- Nunca commitar `.env`
- Chamadas HTTP (`requests.get`) devem usar `run_in_executor` para não bloquear o event loop
- Usar `asyncio.get_running_loop()` (não `get_event_loop()` que é depreciado)
- Sempre inicializar `tmpdir = None` antes de blocos try que criam diretórios temporários
- Validar inputs de rede (domínios/IPs) com `is_valid_host()` antes de passar a subprocess
