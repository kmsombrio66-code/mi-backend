"""
MI - Backend público (baixador de vídeos)
Servidor simples em Flask + yt-dlp + ffmpeg, feito para o Render Free.

Rotas:
  GET  /health      -> {"ok": true}
  POST /preview     {url}                 -> título, autor, capa, duração, qualidades
  POST /download    {url, format_id?}     -> arquivo de vídeo (maior qualidade)
  POST /cut         {url, start, end}     -> trecho cortado em mp4 (segundos)
  POST /transcribe  (upload: file)        -> texto transcrito em português
  POST /cakto-webhook                     -> recebe eventos da Cakto (MI Afiliados)

Limites honestos: YouTube pode bloquear IP de servidor (datacenter) e o
Instagram pode pedir login. Quando isso acontece, respondemos o erro real
em português, sem fingir sucesso.
"""

import os
import re
import shutil
import subprocess
import tempfile
import threading
import uuid
from urllib.parse import urlparse

from flask import Flask, jsonify, request, send_file, after_this_request
import yt_dlp

app = Flask(__name__)

# ---------------------------------------------------------------------------
# Configuração (variáveis de ambiente)
# ---------------------------------------------------------------------------
# Modelo do Whisper: tiny (padrão, leve p/ Render Free 512MB), base, small...
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "tiny")
# Tamanho máximo do upload para transcrição (MB)
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "50"))
# Tamanho máximo de um download (MB) - protege a banda do plano grátis
MAX_DOWNLOAD_MB = int(os.environ.get("MAX_DOWNLOAD_MB", "300"))
# Trecho máximo do corte (segundos) - 30 minutos
MAX_CUT_SECONDS = int(os.environ.get("MAX_CUT_SECONDS", "1800"))
# Duração máxima do vídeo para transcrever (segundos) - 10 minutos
MAX_TRANSCRIBE_SECONDS = int(os.environ.get("MAX_TRANSCRIBE_SECONDS", "600"))

app.config["MAX_CONTENT_LENGTH"] = (MAX_UPLOAD_MB + 10) * 1024 * 1024

ALLOWED_ORIGINS = {
    "https://mi-baixadorr.kmsombrio66.workers.dev",
    "https://orange-snow-ee8b.kmsombrio66.workers.dev",
}
ALLOWED_DOMAINS = (
    "youtube.com", "youtu.be", "youtube-nocookie.com",
    "tiktok.com", "vm.tiktok.com", "vt.tiktok.com",
    "instagram.com",
    "facebook.com", "fb.watch", "fb.com",
)


@app.after_request
def cors(resp):
    origin = request.headers.get("Origin", "")
    if origin in ALLOWED_ORIGINS or re.match(r"^https://[a-z0-9-]+\.kmsombrio66\.workers\.dev$", origin or "") or re.match(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$", origin or "") or origin.startswith("chrome-extension://"):
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Expose-Headers"] = "Content-Disposition"
    return resp


@app.route("/<path:_any>", methods=["OPTIONS"])
@app.route("/", methods=["OPTIONS"])
def preflight(_any=None):
    return ("", 204)


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def erro(msg, status=400):
    return jsonify({"ok": False, "erro": msg}), status


def validar_url(url):
    if not url or not isinstance(url, str):
        return None, "Cole o link do vídeo primeiro."
    url = url.strip()
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.netloc:
        return None, "Esse link não parece válido. Confira e tente de novo."
    host = p.netloc.lower().split("@")[-1].split(":")[0]
    if not any(host == d or host.endswith("." + d) for d in ALLOWED_DOMAINS):
        return None, "Por enquanto a MI aceita links do YouTube, TikTok e Instagram."
    return url, None


def plataforma(url):
    host = urlparse(url).netloc.lower()
    if "tiktok" in host:
        return "tiktok"
    if "instagram" in host:
        return "instagram"
    return "youtube"


def traduzir_erro(e, url):
    """Transforma o erro do yt-dlp numa mensagem honesta em português."""
    s = str(e).lower()
    plat = plataforma(url)
    if "sign in to confirm" in s or "not a bot" in s or "confirm you're not a bot" in s:
        return ("O YouTube bloqueou o download a partir deste servidor "
                "(ele desconfia de IPs de datacenter). Tente de novo mais tarde; "
                "se continuar, esse vídeo não baixa pela versão pública por enquanto."), 502
    if plat == "instagram" and ("login" in s or "rate-limit" in s or "rate limit" in s
                                 or "empty media response" in s or "checkpoint" in s):
        return ("O Instagram pediu login para liberar esse vídeo e o servidor não tem "
                "uma conta logada. Abra o post no Instagram ou tente outro link."), 502
    if "private" in s:
        return "Esse vídeo é privado, então não dá para baixar.", 403
    if "age" in s and ("restrict" in s or "confirm" in s or "sign in" in s):
        return "Esse vídeo tem restrição de idade e pede login, então não dá para baixar aqui.", 403
    if plat == "youtube" and ("not available on this app" in s or "playback on other websites" in s
                              or "requested format is not available" in s):
        return ("O YouTube bloqueou esse vídeo neste servidor agora. "
                "Tente de novo em alguns minutos ou outro link."), 502
    if plat == "youtube" and ("unavailable" in s or "not available" in s):
        # Depois de tentar todos os clientes, "indisponível" no YouTube quase
        # sempre é bloqueio do servidor (IP de datacenter), não vídeo apagado.
        # Não afirmar que foi apagado: seria mentira para o visitante.
        return ("O YouTube bloqueou esse vídeo neste servidor agora (não quer dizer "
                "que ele foi apagado). Tente de novo em alguns minutos, outro link, "
                "ou baixe pelo TikTok quando tiver o mesmo vídeo lá."), 502
    if "unavailable" in s or "not available" in s or "removed" in s or "does not exist" in s:
        return "Esse vídeo não está mais disponível (apagado ou indisponível na sua região).", 404
    if "unsupported url" in s:
        return "Esse link não é de um vídeo que a MI reconhece. Confira se copiou o link certo.", 400
    if "timed out" in s or "timeout" in s or "connection" in s:
        return "A conexão com a plataforma demorou demais. Tente de novo em instantes.", 504
    return "Não consegui baixar esse vídeo agora. Confira o link e tente de novo.", 502


def base_opts(extra=None):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 3,
        "max_filesize": MAX_DOWNLOAD_MB * 1024 * 1024,
        # Um User-Agent de navegador ajuda um pouco contra bloqueios simples.
        "http_headers": {
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/124.0 Safari/537.36"),
        },
    }
    if extra:
        opts.update(extra)
    return opts


# Clientes atuais do yt-dlp (2026): o padrão já usa os mantidos por ele
# (tv_samsung/visionos). android/ios passaram a exigir PO token,
# tv_embedded foi removido e web_safari quebrou — por isso os reservas
# abaixo são os que ainda respondem sem token: android_vr, web_embedded,
# tv e mweb. Se um nome sumir numa versão futura, ele só falha e o
# próximo da fila é tentado.
CLIENTES_YOUTUBE = [None, "android_vr", "web_embedded", "tv", "mweb"]


def executar_ydl(url, montar_opts, baixar):
    """Roda o yt-dlp; no YouTube, se um cliente for bloqueado, tenta os outros.

    O YouTube bloqueia IPs de datacenter de forma intermitente e por cliente:
    o mesmo Shorts pode falhar num cliente e baixar no seguinte.
    """
    clientes = CLIENTES_YOUTUBE if plataforma(url) == "youtube" else [None]
    ultimo_erro = None
    for cliente in clientes:
        opts = montar_opts()
        if cliente:
            opts["extractor_args"] = {"youtube": {"player_client": [cliente]}}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(url, download=baixar)
        except Exception as e:
            ultimo_erro = e
            s = str(e).lower()
            # Erros definitivos não adianta tentar outro cliente.
            # ATENÇÃO: "video unavailable" NÃO é definitivo — é justamente
            # como o YouTube bloqueia Shorts num cliente e libera no outro.
            # Parar aqui (como antes) fazia o conserto nunca tentar os
            # outros clientes e o visitante via sempre o mesmo erro.
            if any(t in s for t in ("private video", "removed by the uploader",
                                    "this video has been removed")):
                raise
    raise ultimo_erro


def extrair_info(url):
    return executar_ydl(url, lambda: base_opts({"skip_download": True}), baixar=False)


def nome_seguro(titulo, ext):
    nome = re.sub(r"[^\w\- ]+", "", titulo or "video", flags=re.UNICODE).strip()
    nome = re.sub(r"\s+", " ", nome)[:80] or "video"
    return f"{nome}.{ext}"


def enviar_arquivo(caminho, nome_download):
    pasta = os.path.dirname(caminho)

    @after_this_request
    def limpar(resp):
        shutil.rmtree(pasta, ignore_errors=True)
        return resp

    return send_file(caminho, as_attachment=True, download_name=nome_download)


# ---------------------------------------------------------------------------
# Rotas
# ---------------------------------------------------------------------------
@app.get("/health")
def health():
    return jsonify({"ok": True, "servico": "mi-backend"})


@app.get("/")
def raiz():
    return jsonify({"ok": True, "servico": "MI - Backend do baixador de vídeos",
                    "rotas": ["/health", "/preview", "/download", "/cut", "/transcribe"]})


@app.post("/preview")
def preview():
    dados = request.get_json(silent=True) or {}
    url, problema = validar_url(dados.get("url"))
    if problema:
        return erro(problema)
    try:
        info = extrair_info(url)
    except Exception as e:  # yt-dlp levanta vários tipos
        msg, status = traduzir_erro(e, url)
        return erro(msg, status)

    qualidades = []
    vistos = set()
    for f in info.get("formats") or []:
        altura = f.get("height")
        if not altura or f.get("vcodec") in (None, "none"):
            continue
        chave = (altura, f.get("fps") or 0)
        if chave in vistos:
            continue
        vistos.add(chave)
        rotulo = f"{altura}p" + (f"{int(f['fps'])}" if (f.get("fps") or 0) > 30 else "")
        qualidades.append({
            "format_id": f.get("format_id"),
            "altura": altura,
            "fps": f.get("fps"),
            "ext": f.get("ext"),
            "rotulo": rotulo,
            "tamanho_aprox_mb": round(f["filesize_approx"] / 1048576, 1)
                if f.get("filesize_approx") else None,
        })
    qualidades.sort(key=lambda q: (q["altura"], q["fps"] or 0), reverse=True)

    return jsonify({
        "ok": True,
        "plataforma": plataforma(url),
        "titulo": info.get("title"),
        "autor": info.get("uploader") or info.get("channel"),
        "thumbnail": info.get("thumbnail"),
        "duracao_segundos": info.get("duration"),
        "qualidades": qualidades,
        "qualidade_maxima": qualidades[0]["rotulo"] if qualidades else None,
    })


@app.post("/download")
def download():
    dados = request.get_json(silent=True) or {}
    url, problema = validar_url(dados.get("url"))
    if problema:
        return erro(problema)
    format_id = dados.get("format_id")
    # Sem format_id: maior qualidade de vídeo + melhor áudio, juntando em mp4
    # sem recomprimir (só remux). Com format_id: aquele formato + melhor áudio.
    formato = f"{format_id}+bestaudio/best" if format_id else "bestvideo+bestaudio/best"

    pasta = tempfile.mkdtemp(prefix="mi-dl-")
    try:
        info = executar_ydl(url, lambda: base_opts({
            "format": formato,
            "merge_output_format": "mp4",
            "outtmpl": os.path.join(pasta, "video.%(ext)s"),
        }), baixar=True)
        arquivos = [os.path.join(pasta, a) for a in os.listdir(pasta)
                    if not a.endswith((".part", ".ytdl"))]
        if not arquivos:
            shutil.rmtree(pasta, ignore_errors=True)
            return erro("O download não gerou arquivo. Tente de novo.", 502)
        caminho = max(arquivos, key=os.path.getsize)
        ext = os.path.splitext(caminho)[1].lstrip(".") or "mp4"
        return enviar_arquivo(caminho, nome_seguro(info.get("title"), ext))
    except Exception as e:
        shutil.rmtree(pasta, ignore_errors=True)
        msg, status = traduzir_erro(e, url)
        return erro(msg, status)


@app.post("/cut")
def cut():
    dados = request.get_json(silent=True) or {}
    url, problema = validar_url(dados.get("url"))
    if problema:
        return erro(problema)
    try:
        inicio = float(dados.get("start"))
        fim = float(dados.get("end"))
    except (TypeError, ValueError):
        return erro("Informe o início e o fim do trecho em segundos (ex.: start 360, end 600).")
    if inicio < 0 or fim <= inicio:
        return erro("O fim do trecho precisa ser depois do início.")
    if fim - inicio > MAX_CUT_SECONDS:
        return erro(f"O trecho pode ter no máximo {MAX_CUT_SECONDS // 60} minutos.")

    pasta = tempfile.mkdtemp(prefix="mi-cut-")
    try:
        # download_ranges baixa só o trecho pedido (quando a plataforma permite),
        # sem baixar o vídeo inteiro. force_keyframes garante corte no segundo certo.
        info = executar_ydl(url, lambda: base_opts({
            "format": "bestvideo+bestaudio/best",
            "merge_output_format": "mp4",
            "outtmpl": os.path.join(pasta, "trecho.%(ext)s"),
            "download_ranges": yt_dlp.utils.download_range_func(None, [(inicio, fim)]),
            "force_keyframes_at_cuts": True,
        }), baixar=True)
        arquivos = [os.path.join(pasta, a) for a in os.listdir(pasta)
                    if not a.endswith((".part", ".ytdl"))]
        if not arquivos:
            shutil.rmtree(pasta, ignore_errors=True)
            return erro("Não consegui cortar esse trecho. Tente de novo.", 502)
        caminho = max(arquivos, key=os.path.getsize)
        return enviar_arquivo(caminho, nome_seguro((info.get("title") or "trecho") + " - trecho", "mp4"))
    except Exception as e:
        shutil.rmtree(pasta, ignore_errors=True)
        msg, status = traduzir_erro(e, url)
        return erro(msg, status)


# ---------------------------------------------------------------------------
# Transcrição (faster-whisper, modelo leve, carregado só quando usado)
# ---------------------------------------------------------------------------
_whisper = None
_whisper_lock = threading.Lock()


def pegar_whisper():
    global _whisper
    with _whisper_lock:
        if _whisper is None:
            from faster_whisper import WhisperModel
            # int8 na CPU: o jeito mais leve de rodar no Render Free (512MB).
            _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
        return _whisper


@app.post("/transcribe")
def transcribe():
    if "file" not in request.files or not request.files["file"].filename:
        return erro("Envie o arquivo de vídeo ou áudio no campo 'file'.")
    arquivo = request.files["file"]
    pasta = tempfile.mkdtemp(prefix="mi-tr-")
    try:
        entrada = os.path.join(pasta, "entrada" + os.path.splitext(arquivo.filename)[1][:10])
        arquivo.save(entrada)
        if os.path.getsize(entrada) > MAX_UPLOAD_MB * 1024 * 1024:
            return erro(f"O arquivo pode ter no máximo {MAX_UPLOAD_MB} MB nesta versão.")

        # Extrai o áudio em WAV 16kHz mono (formato que o Whisper gosta)
        wav = os.path.join(pasta, "audio.wav")
        r = subprocess.run(
            ["ffmpeg", "-y", "-i", entrada, "-vn", "-ac", "1", "-ar", "16000",
             "-t", str(MAX_TRANSCRIBE_SECONDS), wav],
            capture_output=True, text=True, timeout=180,
        )
        if r.returncode != 0 or not os.path.exists(wav):
            return erro("Não consegui ler o áudio desse arquivo. Tente outro vídeo ou áudio.")

        try:
            modelo = pegar_whisper()
        except Exception:
            return erro("A transcrição não está disponível neste servidor agora. "
                        "Tente de novo em alguns minutos.", 503)

        # Lê o WAV nós mesmos e entrega os samples ao Whisper: evita depender
        # do decodificador interno dele (que quebra com versões novas do PyAV).
        import wave as wave_mod
        import numpy as np
        with wave_mod.open(wav, "rb") as w:
            quadros = w.readframes(w.getnframes())
        audio = np.frombuffer(quadros, dtype=np.int16).astype(np.float32) / 32768.0

        segmentos, info = modelo.transcribe(audio, language="pt", vad_filter=True)
        partes = []
        trechos = []
        for seg in segmentos:
            texto = seg.text.strip()
            if texto:
                partes.append(texto)
                trechos.append({"inicio": round(seg.start, 2),
                                "fim": round(seg.end, 2), "texto": texto})
        return jsonify({
            "ok": True,
            "texto": " ".join(partes),
            "idioma": info.language,
            "duracao_segundos": round(info.duration, 1) if info.duration else None,
            "trechos": trechos,
        })
    except subprocess.TimeoutExpired:
        return erro("Esse arquivo demorou demais para processar. Tente um vídeo mais curto.", 504)
    except Exception:
        app.logger.exception("falha na transcrição")
        return erro("A transcrição falhou neste servidor. Tente de novo ou um vídeo mais curto.", 500)
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


# ---------------------------------------------------------------------------
# Feedback do site público (sugestões, avaliações e ideias)
# O site público envia para cá; o Muse recolhe a fila a cada poucos minutos
# e manda tudo para o e-mail do dono (kmsombrio66@gmail.com) pelo Gmail dele.
# ---------------------------------------------------------------------------
import time as _time

_feedback_fila = []
_feedback_lock = threading.Lock()
_FEEDBACK_TIPOS = {"sugestao", "avaliacao", "ideia"}


@app.route("/feedback", methods=["POST"])
def feedback():
    dados = request.get_json(silent=True) or {}
    tipo = str(dados.get("tipo", "")).strip().lower()
    if tipo not in _FEEDBACK_TIPOS:
        return erro("Tipo de feedback inválido.")
    mensagem = str(dados.get("mensagem", "")).strip()[:4000]
    if not mensagem:
        return erro("Escreva uma mensagem antes de enviar.")
    item = {
        "id": uuid.uuid4().hex,
        "tipo": tipo,
        "nome": str(dados.get("nome", "")).strip()[:120],
        "contato": str(dados.get("contato", "")).strip()[:160],
        "titulo": str(dados.get("titulo", "")).strip()[:200],
        "mensagem": mensagem,
        "nota": dados.get("nota"),
        "criado_em": int(_time.time()),
    }
    with _feedback_lock:
        _feedback_fila.append(item)
        del _feedback_fila[:-200]
    return jsonify({"ok": True, "id": item["id"]})


@app.route("/feedback/pendentes", methods=["GET"])
def feedback_pendentes():
    if request.args.get("dono") != "kmsombrio66@gmail.com":
        return jsonify({"ok": True, "itens": []})
    with _feedback_lock:
        return jsonify({"ok": True, "itens": list(_feedback_fila)})


@app.route("/feedback/confirmar", methods=["POST"])
def feedback_confirmar():
    dados = request.get_json(silent=True) or {}
    if dados.get("dono") != "kmsombrio66@gmail.com":
        return erro("Não autorizado.", 403)
    ids = set(dados.get("ids") or [])
    with _feedback_lock:
        antes = len(_feedback_fila)
        _feedback_fila[:] = [i for i in _feedback_fila if i["id"] not in ids]
        removidos = antes - len(_feedback_fila)
    return jsonify({"ok": True, "removidos": removidos})



# ---------------------------------------------------------------------------
# Webhook da Cakto (MI Afiliados - planos PRO)
# A Cakto avisa aqui quando uma compra/assinatura muda de status. Guardamos o
# evento numa fila em memória; o Muse recolhe a fila (só com o dono certo),
# confere o pagamento e libera o PRO. Sem o dono, nada é exposto.
# ---------------------------------------------------------------------------
_cakto_fila = []
_cakto_lock = threading.Lock()


def _cakto_buscar(dados, chaves, profundidade=0):
    """Procura um valor por nome de chave, descendo em dicts/listas aninhados."""
    if profundidade > 4:
        return None
    if isinstance(dados, dict):
        for chave in chaves:
            valor = dados.get(chave)
            if valor not in (None, "", {}, []):
                return valor
        for valor in dados.values():
            achado = _cakto_buscar(valor, chaves, profundidade + 1)
            if achado not in (None, "", {}, []):
                return achado
    elif isinstance(dados, list):
        for valor in dados:
            achado = _cakto_buscar(valor, chaves, profundidade + 1)
            if achado not in (None, "", {}, []):
                return achado
    return None


def _cakto_texto(valor, limite=200):
    if isinstance(valor, dict):
        valor = _cakto_buscar(valor, ["name", "nome", "title", "titulo", "id"])
    if valor is None or isinstance(valor, (dict, list)):
        return None
    return str(valor).strip()[:limite] or None


@app.route("/cakto-webhook", methods=["POST"])
def cakto_webhook():
    dados = request.get_json(silent=True)
    if not isinstance(dados, (dict, list)):
        dados = {}
    evento = _cakto_texto(_cakto_buscar(
        dados, ["event", "evento", "type", "tipo", "name", "nome_evento"]))
    status = _cakto_texto(_cakto_buscar(
        dados, ["status", "payment_status", "order_status", "situacao"]))
    email = _cakto_texto(_cakto_buscar(
        dados, ["email", "buyer_email", "customer_email", "payer_email"]), 160)
    produto = _cakto_texto(_cakto_buscar(
        dados, ["product_name", "produto", "product", "offer_name", "plan_name"]))
    produto_id = _cakto_texto(_cakto_buscar(
        dados, ["product_id", "produto_id", "offer_id", "plan_id"]), 80)
    valor = _cakto_buscar(
        dados, ["amount", "valor", "price", "preco", "total", "value"])
    if isinstance(valor, (dict, list)):
        valor = None
    item = {
        "id": uuid.uuid4().hex,
        "recebido_em": int(_time.time()),
        "evento": evento,
        "status": status,
        "email": email,
        "produto": produto,
        "produto_id": produto_id,
        "valor": valor,
        "teste": bool(_cakto_buscar(dados, ["teste", "test", "is_test"])),
    }
    with _cakto_lock:
        _cakto_fila.append(item)
        del _cakto_fila[:-200]
    return jsonify({"ok": True, "id": item["id"]})


@app.route("/cakto-webhook/pendentes", methods=["GET"])
def cakto_pendentes():
    if request.args.get("dono") != "kmsombrio66@gmail.com":
        return jsonify({"ok": True, "itens": []})
    with _cakto_lock:
        return jsonify({"ok": True, "itens": list(_cakto_fila)})


@app.route("/cakto-webhook/confirmar", methods=["POST"])
def cakto_confirmar():
    dados = request.get_json(silent=True) or {}
    if dados.get("dono") != "kmsombrio66@gmail.com":
        return erro("Não autorizado.", 403)
    ids = set(dados.get("ids") or [])
    with _cakto_lock:
        antes = len(_cakto_fila)
        _cakto_fila[:] = [i for i in _cakto_fila if i["id"] not in ids]
        removidos = antes - len(_cakto_fila)
    return jsonify({"ok": True, "removidos": removidos})

@app.errorhandler(413)
def grande_demais(_e):
    return erro(f"Arquivo grande demais. O limite é {MAX_UPLOAD_MB} MB.", 413)


if __name__ == "__main__":
    porta = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=porta)
