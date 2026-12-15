# MI — Backend público (o "motor" do site)

Este é o servidor que faz o trabalho pesado da MI na versão pública:
baixar vídeos do YouTube/TikTok/Instagram, cortar trechos (Assistente de
Corte) e transcrever vídeo para texto.

A frente do site já está no ar em
https://mi-baixadorr.kmsombrio66.workers.dev — falta ligar este servidor
nela. Para isso, ele precisa morar num lugar ligado 24h. O caminho grátis
é o **Render** (plano Free).

## O que este servidor faz

| Rota | O que faz |
|---|---|
| `GET /health` | Diz se o servidor está acordado |
| `POST /preview` | Recebe o link e devolve título, autor, capa, duração e qualidades reais |
| `POST /download` | Baixa o vídeo na maior qualidade (ou na qualidade escolhida), sem recomprimir |
| `POST /cut` | Corta só o trecho pedido (início e fim em segundos) e entrega em mp4 |
| `POST /transcribe` | Recebe um vídeo/áudio enviado e devolve o texto falado, em português |

## Passo a passo para publicar no Render (grátis)

Você vai precisar de duas contas gratuitas: **GitHub** (guarda os arquivos)
e **Render** (roda o servidor). Nunca passe sua senha para ninguém, nem no chat.

### 1. Colocar os arquivos no GitHub

1. Crie uma conta em https://github.com (se ainda não tiver).
2. Clique em **New repository**, nomeie `mi-backend`, deixe **Public** e crie.
3. Na página do repositório, clique em **uploading an existing file**.
4. Arraste todos os arquivos desta pasta (`app.py`, `Dockerfile`,
   `requirements.txt`, `render.yaml`, `README.md`, `.gitignore`).
5. Clique em **Commit changes**.

### 2. Criar o servidor no Render

1. Crie uma conta em https://render.com — dá para entrar com a conta do GitHub.
2. Clique em **New +** → **Web Service**.
3. Conecte o repositório `mi-backend` que você acabou de criar.
4. Confira as opções:
   - **Runtime/Language:** Docker (ele detecta o `Dockerfile` sozinho)
   - **Instance Type / Plan:** **Free** (importante: é o grátis, sem cartão)
5. Em **Environment Variables**, adicione:
   - `WHISPER_MODEL` = `tiny`
6. Clique em **Create Web Service** e espere o deploy terminar
   (a primeira vez demora alguns minutos).

> Atalho: em vez de Web Service, dá para usar **New + → Blueprint** e
> conectar o mesmo repositório — o arquivo `render.yaml` já configura
> tudo no plano Free.

### 3. Me passar a URL do servidor

Quando o deploy terminar, o Render mostra um endereço tipo:

```
https://mi-backend-xxxx.onrender.com
```

**Copie esse endereço e me mande no chat.** Aí eu ligo a frente do site
(que já está na Cloudflare) nesse servidor, e baixar/cortar/transcrever
passam a funcionar na versão pública. Você só vai precisar enviar o
arquivo atualizado do site na Cloudflare de novo, do mesmo jeito de antes.

Para conferir se o servidor acordou, abra `https://SEU-ENDERECO.onrender.com/health`
no navegador: tem que aparecer `{"ok": true, ...}`.

## Limites honestos do plano grátis

Sem promessa falsa — é isto que acontece no Render Free:

- **O servidor dorme** depois de ~15 minutos sem ninguém usar. A primeira
  pessoa que entrar depois disso espera **~1 minuto** ele acordar. Depois
  fica rápido enquanto tiver uso.
- **Pouca memória (512 MB):** por isso a transcrição usa o modelo
  **tiny** do Whisper, o mais leve. Ele acerta o sentido geral, mas troca
  palavras parecidas às vezes — é menos preciso que a versão aqui do Muse.
  Vídeo para transcrever: até **50 MB** e **10 minutos**.
- **Download limitado a 300 MB** por vídeo e corte de até **30 minutos**,
  para não estourar a banda grátis do mês.
- **YouTube pode bloquear** downloads vindos de servidor (ele desconfia de
  IP de datacenter e pede "confirme que você não é um robô"). Quando
  acontecer, o site mostra esse aviso honestamente em vez de fingir que baixou.
  TikTok costuma funcionar bem; **Instagram pode pedir login** e também
  bloquear alguns vídeos.
- Se um dia a vaquinha render, um plano pago baratinho no Render resolve
  o "dorme", a memória (dá para usar o modelo `base`/`small` da
  transcrição, bem mais preciso) e a banda.

## Configurações (variáveis de ambiente)

| Variável | Padrão | O que faz |
|---|---|---|
| `WHISPER_MODEL` | `tiny` | Modelo de transcrição: `tiny`, `base`, `small`... (maior = mais preciso e mais pesado) |
| `MAX_UPLOAD_MB` | `50` | Tamanho máximo do vídeo para transcrever |
| `MAX_DOWNLOAD_MB` | `300` | Tamanho máximo de um download |
| `MAX_CUT_SECONDS` | `1800` | Trecho máximo do corte (segundos) |
| `MAX_TRANSCRIBE_SECONDS` | `600` | Duração máxima para transcrever (segundos) |

## Rodar no seu computador (opcional, para testar)

```bash
pip install -r requirements.txt
python app.py
# abre em http://localhost:8000/health
```

Precisa ter o **ffmpeg** instalado no computador.
