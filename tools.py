"""
Ferramentas diversas (encurtar URL, imagens, clima)
"""
import asyncio
import logging
import os
from typing import Tuple

import requests
import io
import qrcode
import tempfile
import shutil
import mimetypes
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import ContextTypes
from urllib.parse import quote

from utils import is_authorized

logger = logging.getLogger(__name__)


def _gerar_imagem_bytes(prompt: str) -> Tuple[bytes, str]:
    """Retorna (bytes_png, fonte).

    Usa Pollinations AI – endpoint gratuito gen.pollinations.ai
    """
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("Prompt vazio.")

    errors = []
    # ── Pollinations AI (gratuito, sem chave) ─────────────────────
    try:
        encoded = quote(prompt[:2000])
        url = (
            f"https://image.pollinations.ai/prompt/{encoded}"
            f"?width=1024&height=1024&nologo=true&model=flux"
        )
        img = requests.get(url, timeout=180, allow_redirects=True)
        content_type = img.headers.get("content-type", "")
        if img.ok and ("image" in content_type or len(img.content) > 10_000):
            logger.info("Imagem gerada via Pollinations (image.pollinations.ai)")
            return img.content, "Pollinations (flux)"
        errors.append(f"Pollinations: HTTP {img.status_code}, ct={content_type}")
    except Exception as e:
        errors.append(f"Pollinations: {e}")
        logger.warning("Pollinations falhou: %s", e)

    # Nenhum serviço funcionou
    raise RuntimeError(
        "Nenhum serviço de geração de imagem disponível.\n"
        + "\n".join(f"• {err}" for err in errors)
    )



# 🖼️ /imagem
async def gerar_imagem(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gera uma imagem a partir do prompt (OpenAI ou Pollinations)."""
    if not is_authorized(update):
        return

    status_msg = None
    try:
        if not context.args:
            await update.message.reply_text(
                "Use: /imagem <descrição>\n"
                "Ex: /imagem um gato astronauta no estilo pixel art\n\n"
                "Ou use o botão Imagem no menu e envie só o texto do prompt."
            )
            return

        prompt = " ".join(context.args).strip()
        if len(prompt) > 4000:
            await update.message.reply_text("❌ Prompt muito longo (máx. 4000 caracteres).")
            return

        status_msg = await update.message.reply_text("🎨 Gerando imagem… pode levar até 1–2 minutos.")

        loop = asyncio.get_running_loop()
        image_bytes, fonte = await loop.run_in_executor(None, lambda: _gerar_imagem_bytes(prompt))

        bio = io.BytesIO(image_bytes)
        bio.seek(0)
        caption = f"🖼️ {prompt[:900]}\n\n— {fonte}"
        keyboard = [[InlineKeyboardButton("◀️ Voltar", callback_data="voltar")]]
        reply_markup = InlineKeyboardMarkup(keyboard)

        try:
            await status_msg.delete()
        except Exception:
            pass

        await update.message.reply_photo(
            photo=bio,
            caption=caption[:1024],
            reply_markup=reply_markup,
        )
        logger.info("Imagem gerada (%s chars), fonte=%s", len(prompt), fonte)

    except Exception as e:
        logger.exception("gerar_imagem: %s", e)
        err_txt = f"❌ Erro ao gerar imagem: {str(e)}"
        if status_msg:
            try:
                await status_msg.edit_text(err_txt)
                return
            except Exception:
                pass
        await update.message.reply_text(err_txt)


# 🎵 /audio
async def process_audio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Processa áudio enviado (conversão, cortar, ajustar volume, efeitos simples).

    Uso:
    - Envie/encaminhe um arquivo de áudio/video e responda com:
      /audio convert <formato>
      /audio cut <start_sec> <end_sec>
      /audio volume <dB_change>   (ex: +5 ou -3)
      /audio fadein <ms>
      /audio fadeout <ms>
    """
    if not is_authorized(update):
        return

    tmpdir = None
    try:
        from pydub import AudioSegment

        msg = update.message
        # Permitir que o usuário responda ao arquivo com o comando
        file_msg = msg.reply_to_message if msg.reply_to_message else msg

        file_obj_meta = None
        if getattr(file_msg, 'document', None):
            file_obj_meta = file_msg.document
        elif getattr(file_msg, 'audio', None):
            file_obj_meta = file_msg.audio
        elif getattr(file_msg, 'voice', None):
            file_obj_meta = file_msg.voice
        elif getattr(file_msg, 'video', None):
            file_obj_meta = file_msg.video
        elif getattr(file_msg, 'video_note', None):
            file_obj_meta = file_msg.video_note

        if file_obj_meta is None:
            await msg.reply_text("❌ Envie ou responda a uma mensagem com o arquivo de áudio/video e use: /audio <ação>\nEx: /audio convert mp3")
            return

        if not context.args:
            await msg.reply_text("❌ Subcomando ausente. Use: convert|cut|volume|fadein|fadeout")
            return

        action = context.args[0].lower()

        # Baixar arquivo para temporário
        file_obj = await file_obj_meta.get_file()
        tmpdir = tempfile.mkdtemp(prefix='audio_')

        # Determinar nome do arquivo de entrada
        if getattr(file_obj_meta, 'file_name', None):
            in_name = file_obj_meta.file_name
        else:
            mime = getattr(file_obj_meta, 'mime_type', None) or ''
            ext = mimetypes.guess_extension(mime.split(';')[0]) if mime else None
            in_name = 'input' + (ext or '')

        input_path = os.path.join(tmpdir, in_name)
        await file_obj.download_to_drive(custom_path=input_path)

        # Carregar com pydub
        audio = AudioSegment.from_file(input_path)

        out_path = None

        if action == 'convert':
            if len(context.args) < 2:
                await msg.reply_text("Use: /audio convert <format>\nEx: /audio convert mp3")
                shutil.rmtree(tmpdir, ignore_errors=True)
                return
            fmt = context.args[1].lower()
            out_path = os.path.join(tmpdir, f"output.{fmt}")
            audio.export(out_path, format=fmt)

        elif action == 'cut':
            if len(context.args) < 3:
                await msg.reply_text("Use: /audio cut <start_sec> <end_sec>\nEx: /audio cut 0 60")
                shutil.rmtree(tmpdir, ignore_errors=True)
                return
            start = float(context.args[1]) * 1000
            end = float(context.args[2]) * 1000
            clip = audio[int(start):int(end)]
            out_path = os.path.join(tmpdir, 'output.mp3')
            clip.export(out_path, format='mp3')

        elif action == 'volume':
            if len(context.args) < 2:
                await msg.reply_text("Use: /audio volume <dB_change>\nEx: /audio volume +5")
                shutil.rmtree(tmpdir, ignore_errors=True)
                return
            change = float(context.args[1])
            processed = audio.apply_gain(change)
            out_path = os.path.join(tmpdir, 'output.mp3')
            processed.export(out_path, format='mp3')

        elif action == 'fadein':
            if len(context.args) < 2:
                await msg.reply_text("Use: /audio fadein <ms>\nEx: /audio fadein 3000")
                shutil.rmtree(tmpdir, ignore_errors=True)
                return
            ms = int(context.args[1])
            processed = audio.fade_in(ms)
            out_path = os.path.join(tmpdir, 'output.mp3')
            processed.export(out_path, format='mp3')

        elif action == 'fadeout':
            if len(context.args) < 2:
                await msg.reply_text("Use: /audio fadeout <ms>\nEx: /audio fadeout 3000")
                shutil.rmtree(tmpdir, ignore_errors=True)
                return
            ms = int(context.args[1])
            processed = audio.fade_out(ms)
            out_path = os.path.join(tmpdir, 'output.mp3')
            processed.export(out_path, format='mp3')

        else:
            await msg.reply_text('❌ Ação desconhecida. Uso: convert|cut|volume|fadein|fadeout')
            shutil.rmtree(tmpdir, ignore_errors=True)
            return

        # Enviar arquivo resultante
        if out_path and os.path.exists(out_path):
            size_mb = os.path.getsize(out_path) / (1024*1024)
            if size_mb > 45:
                await msg.reply_text(f"⚠️ Arquivo grande ({size_mb:.1f} MB). O Telegram pode recusar uploads grandes.")
            with open(out_path, 'rb') as f:
                await msg.reply_document(document=f, filename=os.path.basename(out_path),
                                         read_timeout=120, write_timeout=120)

        shutil.rmtree(tmpdir, ignore_errors=True)

    except Exception as e:
        try:
            shutil.rmtree(tmpdir, ignore_errors=True)
        except Exception:
            pass
        await update.message.reply_text(f"Erro: {str(e)}\n\nObservação: O `ffmpeg` precisa estar instalado no sistema para o `pydub` funcionar corretamente.")


# 🔗 /encurta
async def encurtar_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Encurta URLs"""
    if not is_authorized(update):
        return
    
    try:
        if not context.args:
            await update.message.reply_text("Use: /encurta <url>\nEx: /encurta https://www.exemplo.com.br")
            return
        
        url = context.args[0]
        encoded_url = quote(url, safe='')

        api_url = f"https://is.gd/create.php?format=simple&url={encoded_url}"
        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
        loop = asyncio.get_running_loop()
        response = await loop.run_in_executor(
            None, lambda: requests.get(api_url, headers=headers, timeout=5)
        )
        url_curta = response.text.strip()
        
        if url_curta.lower().startswith('http'):
            keyboard = [[InlineKeyboardButton("◀️ Voltar", callback_data="voltar")]]
            reply_markup = InlineKeyboardMarkup(keyboard)
            await update.message.reply_text(f"🔗 URL Encurtada:\n\n{url_curta}", reply_markup=reply_markup)
        else:
            await update.message.reply_text(f"❌ Erro ao encurtar URL! Retorno: {url_curta}")
    
    except Exception as e:
        await update.message.reply_text(f"Erro: {str(e)}")


# 🔳 /qrcode
async def gerar_qrcode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gera um QR code a partir do texto/URL informado e envia como imagem"""
    if not is_authorized(update):
        return

    try:
        if not context.args:
            await update.message.reply_text("Use: /qrcode <texto|url>\nEx: /qrcode https://t.me/seu_bot")
            return

        dados = " ".join(context.args)

        qr = qrcode.QRCode(version=1, box_size=10, border=5)
        qr.add_data(dados)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")

        bio = io.BytesIO()
        img.save(bio, format='PNG')
        bio.seek(0)

        keyboard = [[InlineKeyboardButton("◀️ Voltar", callback_data="voltar")]]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.message.reply_photo(photo=bio, reply_markup=reply_markup)

    except Exception as e:
        await update.message.reply_text(f"Erro: {str(e)}")


# 🖼️→ /conv_img
async def converter_imagem(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Converte uma imagem para outro formato (jpg, png, webp, bmp, gif, tiff, pdf).

    Uso: responda a uma mensagem com imagem com /conv_img <formato>
    Ex: /conv_img pdf
    """
    if not is_authorized(update):
        return

    FORMATOS = {
        'jpg': 'JPEG', 'jpeg': 'JPEG', 'png': 'PNG',
        'webp': 'WEBP', 'bmp': 'BMP', 'gif': 'GIF',
        'tiff': 'TIFF', 'pdf': 'PDF',
    }

    msg = update.message
    file_msg = msg.reply_to_message if msg.reply_to_message else msg

    # Localizar arquivo de imagem
    file_obj_meta = None
    if getattr(file_msg, 'photo', None):
        file_obj_meta = file_msg.photo[-1]
    elif getattr(file_msg, 'document', None):
        doc = file_msg.document
        if doc.mime_type and doc.mime_type.startswith('image/'):
            file_obj_meta = doc

    if file_obj_meta is None:
        await msg.reply_text(
            "❌ Nenhuma imagem encontrada.\n"
            "Responda a uma mensagem com imagem usando:\n"
            "/conv\\_img <formato>\n\n"
            f"Formatos: {', '.join(FORMATOS)}"
        )
        return

    if not context.args:
        await msg.reply_text(
            f"❌ Informe o formato de destino.\nEx: /conv\\_img pdf\n\nFormatos: {', '.join(FORMATOS)}"
        )
        return

    fmt = context.args[0].lower().lstrip('.')
    if fmt not in FORMATOS:
        await msg.reply_text(
            f"❌ Formato inválido: `{fmt}`\nFormatos suportados: {', '.join(FORMATOS)}"
        )
        return

    tmpdir = None
    status_msg = None
    try:
        from PIL import Image

        status_msg = await msg.reply_text(f"🔄 Convertendo para {fmt.upper()}…")

        file_obj = await file_obj_meta.get_file()
        tmpdir = tempfile.mkdtemp(prefix='conv_img_')

        in_path = os.path.join(tmpdir, 'input')
        await file_obj.download_to_drive(custom_path=in_path)

        img = Image.open(in_path)

        ext = 'jpg' if fmt == 'jpeg' else fmt
        out_name = f'convertida.{ext}'
        out_path = os.path.join(tmpdir, out_name)

        pil_fmt = FORMATOS[fmt]

        if pil_fmt in ('JPEG', 'PDF') and img.mode in ('RGBA', 'P', 'LA'):
            img = img.convert('RGB')

        save_kwargs = {'format': pil_fmt}
        if pil_fmt == 'JPEG':
            save_kwargs['quality'] = 95

        img.save(out_path, **save_kwargs)

        try:
            await status_msg.delete()
        except Exception:
            pass
        voltar = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Voltar", callback_data="voltar")]])
        with open(out_path, 'rb') as f:
            await msg.reply_document(document=f, filename=out_name, reply_markup=voltar,
                                     read_timeout=120, write_timeout=120)

    except Exception as e:
        err = f"❌ Erro ao converter: {str(e)}"
        if status_msg:
            try:
                await status_msg.edit_text(err)
            except Exception:
                await msg.reply_text(err)
        else:
            await msg.reply_text(err)
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


# 🌦️ /clima
async def clima(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Obtém informações de clima de uma cidade.

    Uso: /clima <cidade>
    Ex: /clima São Paulo

    Nota: Com OPENWEATHER_API_KEY usa OpenWeatherMap, senão usa open-meteo (gratuito).
    """
    if not is_authorized(update):
        return

    try:
        if not context.args:
            await update.message.reply_text("Use: /clima <cidade>\nEx: /clima São Paulo")
            return

        cidade = " ".join(context.args)

        # Tenta carregar chave da config; se não tiver, usa fallback genérico
        try:
            from config import OPENWEATHER_API_KEY
            api_key = OPENWEATHER_API_KEY
        except ImportError:
            api_key = None

        if not api_key:
            # Fallback: usar API open-meteo (sem chave)
            loop = asyncio.get_running_loop()
            url = f"https://geocoding-api.open-meteo.com/v1/search?name={cidade}&count=1&language=pt&format=json"
            geo_resp = await loop.run_in_executor(
                None, lambda: requests.get(url, timeout=5)
            )
            geo_data = geo_resp.json()

            if not geo_data.get('results'):
                await update.message.reply_text(f"❌ Cidade '{cidade}' não encontrada.")
                return

            lat = geo_data['results'][0]['latitude']
            lon = geo_data['results'][0]['longitude']
            city_name = geo_data['results'][0]['name']

            # Buscar clima
            weather_url = f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m&timezone=auto"
            weather_resp = await loop.run_in_executor(
                None, lambda: requests.get(weather_url, timeout=5)
            )
            weather_data = weather_resp.json()

            current = weather_data['current']
            temp = current['temperature_2m']
            humidity = current['relative_humidity_2m']
            wind = current['wind_speed_10m']
            code = current['weather_code']

            # Weather code mapper simplificado
            code_map = {
                0: "Céu limpo",
                1: "Parcialmente nublado",
                2: "Nublado",
                3: "Muito nublado",
                45: "Neblina",
                48: "Neblina com geada",
                51: "Chuva leve",
                53: "Chuva moderada",
                55: "Chuva forte",
                61: "Chuva",
                63: "Chuva moderada",
                65: "Chuva forte",
                71: "Neve leve",
                73: "Neve",
                75: "Neve pesada",
                80: "Chuva leve intermitente",
                81: "Chuva intermitente",
                82: "Chuva forte intermitente",
                85: "Neve leve intermitente",
                86: "Neve intermediária",
                95: "Trovoada",
                96: "Trovoada com granizo",
                99: "Trovoada com granizo pesado",
            }

            condition = code_map.get(code, f"Código {code}")

            msg = f"Clima em {city_name}:\n\n"
            msg += f"Temperatura: {temp}C\n"
            msg += f"Umidade: {humidity}%\n"
            msg += f"Vento: {wind} km/h\n"
            msg += f"Condicao: {condition}"

            keyboard = [[InlineKeyboardButton("Voltar", callback_data="voltar")]]
            reply_markup = InlineKeyboardMarkup(keyboard)
            await update.message.reply_text(msg, reply_markup=reply_markup)
            return

        # Com chave OpenWeatherMap
        loop = asyncio.get_running_loop()
        url = f"https://api.openweathermap.org/data/2.5/weather?q={cidade}&appid={api_key}&units=metric&lang=pt_br"
        response = await loop.run_in_executor(
            None, lambda: requests.get(url, timeout=5)
        )
        data = response.json()

        if data.get('cod') != 200:
            await update.message.reply_text(f"❌ Cidade '{cidade}' não encontrada.")
            return

        temp = data['main']['temp']
        humidity = data['main']['humidity']
        condition = data['weather'][0]['description'].capitalize()
        wind = data['wind']['speed']

        msg = f"Clima em {data['name']}, {data['sys']['country']}:\n\n"
        msg += f"Temperatura: {temp}C\n"
        msg += f"Umidade: {humidity}%\n"
        msg += f"Vento: {wind} m/s\n"
        msg += f"Condicao: {condition}"

        keyboard = [[InlineKeyboardButton("Voltar", callback_data="voltar")]]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.message.reply_text(msg, reply_markup=reply_markup)

    except Exception as e:
        await update.message.reply_text(f"Erro: {str(e)}")