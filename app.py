import asyncio
import io
import os
import secrets
import uuid
from functools import wraps
from urllib.parse import quote

import edge_tts
import pyotp
import requests
from flask import Flask, jsonify, redirect, render_template, request, send_file, session, url_for
from pypdf import PdfReader

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", secrets.token_hex(32))

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
WEB_SENHA = os.environ.get("WEB_SENHA", "").strip()
AEGIS_SECRET = os.environ.get("AEGIS_SECRET", "").strip().replace(" ", "")

LIVROS_MEMORIA = {}

PERSONAS = {
    "normal": "Você é o Sanguis Web, um assistente estratégico, direto, inteligente e objetivo. Responda em português do Brasil.",
    "bope": "Você é um instrutor operacional estilo BOPE: direto ao ponto, disciplinado, tático, sem enrolação e focado em execução máxima. Responda em português do Brasil.",
    "overdrive": "Você está em modo Overdrive: raciocínio analítico profundo, estratégico, frio, visionário e de altíssima precisão técnica. Responda em português do Brasil.",
}


def login_obrigatorio(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("autenticado"):
            if request.path.startswith("/api/"):
                return jsonify({"erro": "Sessão expirada. Faça login novamente."}), 401
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return wrapper


def chamar_gemini(prompt: str, sistema: str = PERSONAS["normal"]) -> str:
    if not GEMINI_API_KEY:
        return "Erro: GEMINI_API_KEY não configurada nas variáveis de ambiente do Render."

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "systemInstruction": {"parts": [{"text": sistema}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.7},
    }
    try:
        resp = requests.post(url, json=payload, timeout=45)
        data = resp.json()
        if resp.status_code != 200:
            msg = data.get("error", {}).get("message", resp.text)
            return f"Erro na API Gemini ({resp.status_code}): {msg}"
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as e:
        return f"Falha de conexão com a IA: {e}"


async def _sintetizar_audio(texto: str, voz: str) -> bytes:
    comunicador = edge_tts.Communicate(texto[:3500], voz)
    buffer = bytearray()
    async for parte in comunicador.stream():
        if parte["type"] == "audio":
            buffer.extend(parte["data"])
    return bytes(buffer)


@app.route("/health")
def health():
    return "Sanguis Web Online", 200


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("autenticado"):
        return redirect(url_for("painel"))

    erro = None
    if request.method == "POST":
        senha = request.form.get("senha", "").strip()
        codigo = request.form.get("codigo", "").strip().replace(" ", "")

        senha_ok = bool(WEB_SENHA) and secrets.compare_digest(senha, WEB_SENHA)
        aegis_ok = True
        if AEGIS_SECRET:
            try:
                totp = pyotp.TOTP(AEGIS_SECRET)
                aegis_ok = totp.verify(codigo, valid_window=1)
            except Exception:
                aegis_ok = False

        if senha_ok and aegis_ok:
            session["autenticado"] = True
            session["uid"] = str(uuid.uuid4())
            return redirect(url_for("painel"))
        erro = "Senha ou código do Aegis inválido."

    return render_template("login.html", erro=erro, usa_aegis=bool(AEGIS_SECRET))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_obrigatorio
def painel():
    return render_template("painel.html")


@app.route("/api/chat", methods=["POST"])
@login_obrigatorio
def api_chat():
    dados = request.get_json(silent=True) or {}
    mensagem = (dados.get("mensagem") or "").strip()
    modo = dados.get("modo", "normal")
    if not mensagem:
        return jsonify({"erro": "Mensagem vazia."}), 400

    sistema = PERSONAS.get(modo, PERSONAS["normal"])
    resposta = chamar_gemini(mensagem, sistema)
    return jsonify({"resposta": resposta})


@app.route("/api/tts", methods=["POST"])
@login_obrigatorio
def api_tts():
    dados = request.get_json(silent=True) or {}
    texto = (dados.get("texto") or "").strip()
    voz = dados.get("voz", "pt-BR-AntonioNeural")
    if not texto:
        return jsonify({"erro": "Sem texto para narrar."}), 400

    try:
        mp3_bytes = asyncio.run(_sintetizar_audio(texto, voz))
        return send_file(io.BytesIO(mp3_bytes), mimetype="audio/mpeg")
    except Exception as e:
        return jsonify({"erro": f"Erro ao gerar áudio: {e}"}), 500


@app.route("/api/pdf/upload", methods=["POST"])
@login_obrigatorio
def api_pdf_upload():
    arquivo = request.files.get("pdf")
    if not arquivo or not arquivo.filename.lower().endswith(".pdf"):
        return jsonify({"erro": "Envie um arquivo .pdf válido."}), 400

    try:
        leitor = PdfReader(arquivo.stream)
        paginas = []
        for page in leitor.pages:
            txt = (page.extract_text() or "").strip()
            paginas.append(txt)

        uid = session.get("uid", "default")
        LIVROS_MEMORIA[uid] = {"titulo": arquivo.filename, "paginas": paginas}
        return jsonify({"titulo": arquivo.filename, "total_paginas": len(paginas)})
    except Exception as e:
        return jsonify({"erro": f"Falha ao ler PDF: {e}"}), 500


@app.route("/api/pdf/pagina", methods=["POST"])
@login_obrigatorio
def api_pdf_pagina():
    uid = session.get("uid", "default")
    livro = LIVROS_MEMORIA.get(uid)
    if not livro:
        return jsonify({"erro": "Nenhum PDF carregado nesta sessão."}), 404

    dados = request.get_json(silent=True) or {}
    num = int(dados.get("pagina", 1))
    total = len(livro["paginas"])
    num = max(1, min(num, total))

    texto_pagina = livro["paginas"][num - 1]
    if len(texto_pagina) < 15:
        resumo = "Página sem texto selecionável (capa, imagem escaneada ou folha em branco)."
    else:
        prompt = f"Resuma os pontos principais desta página de livro em tópicos curtos e claros (máximo 5 tópicos):\n\n{texto_pagina[:6000]}"
        resumo = chamar_gemini(prompt)

    return jsonify({
        "titulo": livro["titulo"],
        "pagina": num,
        "total": total,
        "texto": texto_pagina or "[Página sem texto legível]",
        "resumo": resumo,
    })


@app.route("/api/imagem", methods=["POST"])
@login_obrigatorio
def api_imagem():
    dados = request.get_json(silent=True) or {}
    prompt = (dados.get("prompt") or "").strip()
    estilo = (dados.get("estilo") or "").strip()
    if not prompt:
        return jsonify({"erro": "Descreva a imagem desejada."}), 400

    prompt_final = f"{prompt}, {estilo}, high detail, 8k" if estilo else prompt
    seed = secrets.randbelow(999999)
    url = f"https://image.pollinations.ai/prompt/{quote(prompt_final)}?width=1024&height=1024&seed={seed}&nologo=true"
    return jsonify({"url": url})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
