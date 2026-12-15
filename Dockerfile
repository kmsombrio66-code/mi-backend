FROM python:3.12-slim

# ffmpeg é quem corta/junta os vídeos e extrai o áudio da transcrição
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
# yt-dlp precisa estar sempre atualizado (YouTube/TikTok/Instagram mudam direto)
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir --upgrade yt-dlp

COPY app.py .

# O Render define a porta na variável PORT
ENV PORT=10000
EXPOSE 10000

# 1 worker (memória do plano grátis é pouca) e timeout longo p/ download/transcrição
CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 300 app:app"]
