import sqlite3
import face_recognition
import numpy as np
import os
import datetime
import time
import threading
import requests
import base64
import csv
import io
import pyttsx3
import glob
import markdown
import google.generativeai as genai
import PIL.Image
import pygame
import psutil
from flask import Flask, request, render_template_string, redirect, url_for, flash, jsonify, session, Response, \
    send_file
from werkzeug.security import generate_password_hash, check_password_hash
from gtts import gTTS

# ================= CONFIGURACIÓN =================
app = Flask(__name__)
app.secret_key = "educajas_master_key_2025"
DB_FILE = "educajas_security.db"
UPLOAD_FOLDER = 'static/uploads'
CAPTURA_FOLDER = 'static/capturas'
TEMP_FOLDER = 'static/temp'
AUDIO_FOLDER = 'static/audio'
for d in [UPLOAD_FOLDER, CAPTURA_FOLDER, TEMP_FOLDER, AUDIO_FOLDER]: os.makedirs(d, exist_ok=True)

# --- GEMINI ---
# 👇 ¡PEGA TU API KEY AQUÍ! 👇
GEMINI_API_KEY = "AIzaSyCpbufRPPQIXhf1yyJ7dA4O1OCsrKtL25k"
try:
    genai.configure(api_key=GEMINI_API_KEY)
    model = genai.GenerativeModel('gemini-2.5-flash')
    vision_model = genai.GenerativeModel('gemini-2.5-flash')
except:
    pass

# --- HARDWARE ---
# 👇 ¡VERIFICA TU IP! 👇
ESP32_IP = "192.168.80.5"
ESP32_STREAM_URL = f"http://{ESP32_IP}:81/stream"
ESP32_CAPTURE_URL = f"http://{ESP32_IP}/capture"

TIEMPO_COOLDOWN = 30;
SCAN_INTERVAL = 2.0

system_state = {
    "camera_online": False,
    "people_inside": 0,
    "last_scan": None,
    "last_event_type": None
}

try:
    pygame.mixer.init()
except:
    pass


# ================= UTILIDADES =================
def limpiar_temporales():
    for f in glob.glob(f"{TEMP_FOLDER}/*") + glob.glob(f"{AUDIO_FOLDER}/*"):
        try:
            os.remove(f)
        except:
            pass


limpiar_temporales()


def hablar(texto):
    def _thread():
        try:
            filename = f"{AUDIO_FOLDER}/v_{int(time.time())}_{os.getpid()}.mp3"
            gTTS(text=texto, lang='es', tld='com.mx').save(filename)
            pygame.mixer.music.load(filename);
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy(): time.sleep(0.1)
        except:
            try:
                e = pyttsx3.init(); e.setProperty('rate', 150); e.say(texto); e.runAndWait()
            except:
                pass

    threading.Thread(target=_thread).start()


def generar_saludo_ia(nombre, tipo):
    try:
        h = datetime.datetime.now().hour
        m = "mañana" if h < 12 else "tarde" if h < 19 else "noche"
        p = f"Saludo corto (max 6 palabras) para {nombre}, entra en la {m}." if tipo == "ENTRADA" else f"Despedida corta (max 6 palabras) para {nombre}."
        return model.generate_content(p).text.strip()
    except:
        return f"Hola {nombre}"


def get_db(): c = sqlite3.connect(DB_FILE); c.row_factory = sqlite3.Row; return c


def init_db():
    c = get_db();
    cur = c.cursor()
    cur.execute(
        "CREATE TABLE IF NOT EXISTS usuarios (id INTEGER PRIMARY KEY, nombre TEXT, codigo TEXT, foto_path TEXT, encoding BLOB)")
    cur.execute(
        "CREATE TABLE IF NOT EXISTS registros (id INTEGER PRIMARY KEY, usuario_id INTEGER, nombre TEXT, tipo TEXT, confianza TEXT, timestamp DATETIME DEFAULT CURRENT_TIMESTAMP, foto_evidencia TEXT)")
    cur.execute("CREATE TABLE IF NOT EXISTS admins (id INTEGER PRIMARY KEY, username TEXT UNIQUE, password TEXT)")
    cur.execute("SELECT count(*) FROM admins WHERE username='admin'")
    if cur.fetchone()[0] == 0: cur.execute("INSERT INTO admins (username, password) VALUES (?,?)",
                                           ('admin', generate_password_hash("admin")))
    c.commit();
    c.close()


init_db()


# ================= LÓGICA IA =================
def consultar_gemini_reporte():
    c = get_db();
    logs = c.execute("SELECT nombre,tipo,timestamp FROM registros ORDER BY id DESC LIMIT 15").fetchall();
    c.close()
    if not logs: return "Sin datos."
    d = "\n".join([f"{l['timestamp']}: {l['nombre']} ({l['tipo']})" for l in logs])
    try:
        return model.generate_content(f"Analiza accesos como Jefe Seguridad: {d}. Reporte HTML breve.").text
    except Exception as e:
        return str(e)


def consultar_gemini_chat(p):
    c = get_db();
    logs = c.execute("SELECT nombre,tipo,timestamp FROM registros ORDER BY id DESC LIMIT 20").fetchall();
    c.close()
    d = "\n".join([f"{l['timestamp']}: {l['nombre']}" for l in logs])
    try:
        return model.generate_content(f"Asistente Seguridad. Datos: {d}. Pregunta: {p}. Breve.").text
    except Exception as e:
        return str(e)


def analizar_vision(path):
    try:
        img = PIL.Image.open(path)
        try:
            return vision_model.generate_content(["Describe persona (edad, ropa) lista HTML.", img]).text
        except:
            return "Modelo visión no disponible."
    except:
        return "Error imagen."


# ================= LÓGICA BIOMETRÍA =================
def determinar_movimiento(uid):
    if uid is None: return "ALERTA"
    c = get_db();
    ult = c.execute("SELECT tipo, timestamp FROM registros WHERE usuario_id=? ORDER BY id DESC LIMIT 1",
                    (uid,)).fetchone();
    c.close()
    if not ult: return "ENTRADA"
    try:
        t = datetime.datetime.strptime(ult['timestamp'], '%Y-%m-%d %H:%M:%S')
    except:
        t = datetime.datetime.now()
    if (datetime.datetime.now() - t).total_seconds() < TIEMPO_COOLDOWN: return None
    return "SALIDA" if ult['tipo'] == "ENTRADA" else "ENTRADA"


def update_counters():
    c = get_db();
    us = c.execute("SELECT id FROM usuarios").fetchall()
    cnt = 0
    for u in us:
        l = c.execute("SELECT tipo FROM registros WHERE usuario_id=? ORDER BY id DESC LIMIT 1", (u['id'],)).fetchone()
        if l and l['tipo'] == 'ENTRADA': cnt += 1
    system_state['people_inside'] = cnt;
    c.close()


def scanner():
    print("--- VIGILANCIA ---")
    while True:
        try:
            try:
                r = requests.get(ESP32_CAPTURE_URL, timeout=3)
                system_state['camera_online'] = (r.status_code == 200)
                if not system_state['camera_online']: time.sleep(SCAN_INTERVAL); continue
                img_bytes = r.content
            except:
                system_state['camera_online'] = False; time.sleep(SCAN_INTERVAL); continue

            path = os.path.join(CAPTURA_FOLDER, "scan.jpg");
            with open(path, 'wb') as f:
                f.write(img_bytes)

            img = face_recognition.load_image_file(path)
            locs = face_recognition.face_locations(img)
            encs = face_recognition.face_encodings(img, locs)

            if encs:
                c = get_db();
                us = c.execute("SELECT id,nombre,encoding FROM usuarios").fetchall();
                c.close()
                known = [np.frombuffer(u['encoding'], dtype=np.float64) for u in us]
                ids = [u['id'] for u in us];
                names = [u['nombre'] for u in us]

                for enc in encs:
                    name = "Desconocido";
                    uid = None;
                    score = "0%"
                    if known:
                        match = face_recognition.compare_faces(known, enc, 0.5);
                        dist = face_recognition.face_distance(known, enc)
                        if True in match:
                            idx = np.argmin(dist)
                            if match[idx]: name = names[idx]; uid = ids[
                                idx]; score = f"{max(0, (1.0 - dist[idx]) * 100):.1f}%"

                    tipo = determinar_movimiento(uid)
                    if tipo:
                        system_state['last_event_type'] = tipo if name != "Desconocido" else "ALERTA"

                        # SALUDO INMEDIATO (Sin esperas)
                        if name != "Desconocido":
                            msg = generar_saludo_ia(name, tipo)
                            hablar(msg)
                        else:
                            hablar("Alerta de seguridad.")

                        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S");
                        fpath = os.path.join(CAPTURA_FOLDER, f"log_{ts}.jpg")
                        with open(fpath, 'wb') as f:
                            f.write(img_bytes)
                        c = get_db();
                        c.execute(
                            "INSERT INTO registros (usuario_id,nombre,tipo,confianza,foto_evidencia) VALUES (?,?,?,?,?)",
                            (uid, name, tipo, score, fpath));
                        c.commit();
                        c.close()
                        update_counters();
                        break
        except Exception as e:
            print(f"Error en scanner: {e}")  # Log the error
        time.sleep(SCAN_INTERVAL)
        if system_state['last_event_type']: time.sleep(2); system_state['last_event_type'] = None


threading.Thread(target=scanner, daemon=True).start()

# ================= INTERFAZ (FONDO RED NEURONAL GLOBAL) =================
BASE_HTML = """
<!DOCTYPE html>
<html lang="es" data-bs-theme="dark">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Comfamiliar Security</title>
    <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
    <link href="https://fonts.googleapis.com/css2?family=Poppins:wght@300;400;600;700&family=Orbitron:wght@400;700&display=swap" rel="stylesheet">
    <script src="https://cdn.jsdelivr.net/particles.js/2.0.0/particles.min.js"></script>
    <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
    <script src="https://cdn.jsdelivr.net/npm/sweetalert2@11"></script>

    <style>
        :root { --primary: #004A8F; --accent: #00d4ff; }

        /* FONDO NEURONAL GLOBAL */
        body { margin: 0; overflow-x: hidden; font-family: 'Poppins', sans-serif; background-color: #0b0e14; color: #e0e0e0; }
        #particles-js { position: fixed; width: 100%; height: 100%; top: 0; left: 0; z-index: -1; background: linear-gradient(135deg, #0b0e14 0%, #1b2735 100%); }

        /* BARRA DE NAVEGACIÓN GLASS */
        .header-grad { background: rgba(0, 74, 143, 0.8); backdrop-filter: blur(10px); box-shadow: 0 4px 20px rgba(0,0,0,0.4); border-bottom: 1px solid rgba(255,255,255,0.1); }
        .navbar-brand { font-family: 'Orbitron', sans-serif; letter-spacing: 1px; text-shadow: 0 0 10px var(--accent); }

        /* TARJETAS TRANSPARENTES */
        .card { 
            background: rgba(20, 25, 35, 0.7); 
            backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px);
            border: 1px solid rgba(255, 255, 255, 0.1);
            border-radius: 16px; 
            box-shadow: 0 8px 32px 0 rgba(0, 0, 0, 0.37); 
            transition: transform 0.3s;
        }
        .card:hover { transform: translateY(-5px); border-color: var(--accent); box-shadow: 0 0 20px rgba(0, 212, 255, 0.2); }

        /* TABLAS */
        .table { color: #ccc; }
        .table-light { background-color: rgba(255,255,255,0.1); color: #fff; border-bottom: 2px solid var(--primary); }
        .table-hover tbody tr:hover { background-color: rgba(0, 212, 255, 0.1); color: #fff; }

        /* HUD & MONITOR */
        .hud-container { position: relative; border: 2px solid #333; background: #000; border-radius: 8px; overflow: hidden; width:100%; }
        .hud-overlay { position: absolute; top:0; left:0; width:100%; height:100%; pointer-events:none; z-index:10; }
        .hud-line { width:100%; height:2px; background:rgba(0,255,255,0.5); position:absolute; animation:scan 3s infinite linear; }
        .hud-text { position: absolute; font-family: 'Orbitron', monospace; font-size: 10px; color: #00ffff; text-shadow: 0 0 5px #00ffff; }
        .ht-top { top: 12px; left: 50%; transform: translateX(-50%); background: rgba(0,0,0,0.5); padding: 2px 5px; }
        @keyframes scan { 0%{top:0} 100%{top:100%} }
        @keyframes popIn { 0% { transform: scale(0.9); opacity: 0.5; } 100% { transform: scale(1); opacity: 1; } }
        .animate-pop { animation: popIn 0.5s ease-out; }

        .img-log { width: 80px; height: 60px; object-fit: cover; border-radius: 6px; cursor: pointer; border: 1px solid #555; }
        .score-badge { font-weight: bold; padding: 5px 10px; border-radius: 20px; font-family: 'Orbitron'; }

        /* Chatbot */
        .chat-btn { position: fixed; bottom: 30px; right: 30px; width: 60px; height: 60px; border-radius: 50%; background: var(--primary); color: white; border: none; font-size: 24px; z-index: 999; box-shadow: 0 0 20px var(--accent); }
        .chat-window { position: fixed; bottom: 100px; right: 30px; width: 350px; height: 450px; background: rgba(20,20,20,0.95); border-radius: 15px; border: 1px solid #444; display: none; flex-direction: column; z-index: 999; backdrop-filter: blur(10px); }
        .chat-body { flex: 1; padding: 15px; overflow-y: auto; }
        .msg-user { background: var(--primary); color: white; align-self: flex-end; border-radius: 15px 15px 0 15px; padding: 8px 12px; margin-bottom: 8px; max-width: 80%; }
        .msg-bot { background: #333; color: #eee; align-self: flex-start; border-radius: 15px 15px 15px 0; padding: 8px 12px; margin-bottom: 8px; border: 1px solid #555; max-width: 80%; }
    </style>
</head>
<body>
<div id="particles-js"></div> <nav class="navbar navbar-expand-lg navbar-dark header-grad sticky-top">
  <div class="container">
    <a class="navbar-brand fw-bold" href="/"><i class="fas fa-shield-alt me-2"></i>COMFAMILIAR SEC</a>
    <div class="collapse navbar-collapse flex-grow-0">
        <ul class="navbar-nav">
        {% if session.get('logged_in') %}
            <li class="nav-item"><a href="/" class="nav-link">Dashboard</a></li>
            <li class="nav-item"><a href="/usuarios" class="nav-link">Estudiantes</a></li>
            <li class="nav-item dropdown">
                <a class="nav-link dropdown-toggle" href="#" data-bs-toggle="dropdown">Admin</a>
                <ul class="dropdown-menu shadow-lg dropdown-menu-dark">
                    <li><a class="dropdown-item" href="#" onclick="openExportModal()">Reporte CSV</a></li>
                    <li><a class="dropdown-item" href="/backup_db">Backup BD</a></li>
                    <li><hr class="dropdown-divider"></li>
                    <li><a class="dropdown-item text-danger" href="#" onclick="confirmClear()">Limpiar Historial</a></li>
                </ul>
            </li>
            <li class="nav-item"><a href="/logout" class="nav-link text-danger"><i class="fas fa-sign-out-alt"></i></a></li>
        {% else %}
            <li class="nav-item"><a href="/login" class="btn btn-sm btn-outline-info fw-bold">Acceso</a></li>
        {% endif %}
        </ul>
    </div>
  </div>
</nav>

<div class="container py-4">
    <div id="flash-data" style="display:none;">
        {% with messages = get_flashed_messages(with_categories=true) %}
            {% if messages %}{% for c, m in messages %}<div data-type="{{c}}" data-msg="{{m}}"></div>{% endfor %}{% endif %}
        {% endwith %}
    </div>
    {% block content %}{% endblock %}
</div>

<div class="modal fade" id="exportModal" tabindex="-1"><div class="modal-dialog modal-dialog-centered"><div class="modal-content bg-dark border border-secondary shadow"><div class="modal-header border-bottom-0"><h5 class="modal-title text-white">Reporte</h5><button class="btn-close btn-close-white" data-bs-dismiss="modal"></button></div><div class="modal-body"><form action="/exportar" method="get"><div class="mb-3"><label class="text-light">Desde:</label><input type="date" name="start" class="form-control bg-secondary text-white border-0" required></div><div class="mb-3"><label class="text-light">Hasta:</label><input type="date" name="end" class="form-control bg-secondary text-white border-0" required></div><button class="btn btn-success w-100">Descargar</button></form></div></div></div></div>

{% if session.get('logged_in') %}
<button class="chat-btn" onclick="toggleChat()"><i class="fas fa-robot"></i></button>
<div class="chat-window" id="chatWindow"><div class="p-3 bg-primary text-white d-flex justify-content-between rounded-top"><span class="fw-bold">Asistente IA</span><button onclick="toggleChat()" class="btn btn-sm text-white"><i class="fas fa-times"></i></button></div><div class="chat-body" id="chatBody"><div class="msg msg-bot">Hola. Soy tu asistente.</div></div><div class="p-2 border-top border-secondary d-flex"><input id="chatInput" class="form-control bg-dark text-white border-secondary me-2" placeholder="Pregunta..." onkeypress="if(event.key==='Enter') sendChat()"><button onclick="sendChat()" class="btn btn-primary"><i class="fas fa-paper-plane"></i></button></div></div>
{% endif %}

<div class="modal fade" id="evidenceModal" tabindex="-1"><div class="modal-dialog modal-lg"><div class="modal-content bg-dark border border-secondary shadow"><div class="modal-header border-bottom-0"><h5 class="modal-title text-info">Análisis Biométrico</h5><button class="btn-close btn-close-white" data-bs-dismiss="modal"></button></div><div class="modal-body text-center"><div class="row align-items-center mb-3"><div class="col-5"><small class="text-muted">ORIGINAL</small><img id="modOrig" class="img-fluid rounded" style="height:150px;object-fit:cover;"><h6 class="mt-2 text-white" id="modName"></h6></div><div class="col-2"><span id="modScore" class="score-badge bg-success text-white"></span></div><div class="col-5"><small class="text-muted">CAPTURA</small><img id="modCap" class="img-fluid rounded border border-danger" style="height:150px;object-fit:cover;"><h6 class="mt-2 text-light" id="modTime"></h6></div></div><button id="btnVis" class="btn btn-outline-info w-100" onclick="runVision()">👁️ ANÁLISIS IA</button><div id="visRes" class="mt-3 text-start small border border-secondary p-2 rounded bg-secondary text-white d-none"></div></div></div></div></div>
<div class="modal fade" id="aiModal" tabindex="-1"><div class="modal-dialog modal-lg"><div class="modal-content bg-dark border border-secondary shadow"><div class="modal-header border-bottom-0"><h5 class="modal-title text-info">Informe Gemini</h5><button class="btn-close btn-close-white" data-bs-dismiss="modal"></button></div><div class="modal-body"><div id="aiLoad" class="text-center py-4"><div class="spinner-border text-info"></div></div><div id="aiRes" class="d-none text-white"></div></div></div></div></div>

<script>
    // CONFIGURACIÓN DE PARTICLES.JS (FONDO NEURONAL)
    particlesJS("particles-js", {
      "particles": { "number": { "value": 60, "density": { "enable": true, "value_area": 800 } }, "color": { "value": "#00d4ff" }, "shape": { "type": "circle" }, "opacity": { "value": 0.3 }, "size": { "value": 3 }, "line_linked": { "enable": true, "distance": 150, "color": "#00d4ff", "opacity": 0.2, "width": 1 }, "move": { "enable": true, "speed": 1, "direction": "none", "random": false, "straight": false, "out_mode": "out", "bounce": false } },
      "interactivity": { "detect_on": "canvas", "events": { "onhover": { "enable": false }, "onclick": { "enable": false } } },
      "retina_detect": true
    });

    document.addEventListener('DOMContentLoaded', () => {
        document.querySelectorAll('#flash-data div').forEach(d => {
            let icon = 'info'; if(d.dataset.type==='success')icon='success'; if(d.dataset.type==='danger')icon='error'; if(d.dataset.type==='warning')icon='warning';
            Swal.fire({ icon: icon, title: d.dataset.msg, toast: true, position: 'top-end', showConfirmButton: false, timer: 3000, timerProgressBar: true, background: '#1e1e1e', color: '#fff' });
        });
    });

    function confirmClear() { Swal.fire({ title: '¿Borrar Historial?', background:'#1e1e1e', color:'#fff', showCancelButton: true, confirmButtonText: 'Sí' }).then((r) => { if (r.isConfirmed) window.location.href = "/limpiar_historial"; }) }
    function confirmDelUser(url) { Swal.fire({ title: '¿Borrar?', background:'#1e1e1e', color:'#fff', showCancelButton: true, confirmButtonColor: '#d33', confirmButtonText: 'Sí' }).then((r) => { if (r.isConfirmed) window.location.href = url; }) }
    function openExportModal() { new bootstrap.Modal(document.getElementById('exportModal')).show(); }
    function showEv(cap, orig, nom, sc, tm) {
        let curImg=cap; document.getElementById('modCap').src='/'+cap; document.getElementById('modOrig').src=orig?'/'+orig:'https://via.placeholder.com/300';
        document.getElementById('modName').innerText=nom; document.getElementById('modScore').innerText=sc||'0%'; document.getElementById('modTime').innerText=tm;
        document.getElementById('visRes').classList.add('d-none'); 
        document.getElementById('btnVis').onclick = function() { runVision(curImg); };
        new bootstrap.Modal(document.getElementById('evidenceModal')).show();
    }
    function runVision(path) {
        document.getElementById('btnVis').innerHTML='...';
        fetch('/api/analyze_vision',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path:path})})
        .then(r=>r.json()).then(d=>{ 
            document.getElementById('visRes').innerHTML=d.html; document.getElementById('visRes').classList.remove('d-none'); 
            document.getElementById('btnVis').innerHTML='👁️ ANÁLISIS IA';
        });
    }
    function openRep() {
        new bootstrap.Modal(document.getElementById('aiModal')).show();
        document.getElementById('aiLoad').classList.remove('d-none'); document.getElementById('aiRes').classList.add('d-none');
        fetch('/api/gemini_report').then(r=>r.json()).then(d=>{
            document.getElementById('aiLoad').classList.add('d-none'); document.getElementById('aiRes').classList.remove('d-none');
            document.getElementById('aiRes').innerHTML = d.status==='ok'?d.html:d.msg;
        });
    }
    function toggleChat(){ const c=document.getElementById('chatWindow'); c.style.display=c.style.display==='flex'?'none':'flex'; }
    function sendChat(){
        const i=document.getElementById('chatInput'); const m=i.value.trim(); if(!m)return;
        const b=document.getElementById('chatBody'); b.innerHTML+=`<div class="msg msg-user">${m}</div>`; i.value=''; b.scrollTop=b.scrollHeight;
        fetch('/api/chat_ia',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pregunta:m})})
        .then(r=>r.json()).then(d=>{ b.innerHTML+=`<div class="msg msg-bot">${d.respuesta}</div>`; b.scrollTop=b.scrollHeight; });
    }
</script>
<script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/js/bootstrap.bundle.min.js"></script>
</body>
</html>
"""


@app.route('/')
def index():
    return render_template_string(BASE_HTML.replace('{% block content %}{% endblock %}', """
    <div class="row mb-4">
        <div class="col-md-3"><div class="card h-100"><div class="card-body d-flex align-items-center"><div class="display-4 text-primary me-3"><i class="fas fa-user-graduate"></i></div><div><h3 class="mb-0 fw-bold" id="kpi-total">--</h3><small class="text-muted">Total Inscritos</small></div></div></div></div>
        <div class="col-md-3"><div class="card h-100"><div class="card-body d-flex align-items-center"><div class="display-4 text-success me-3"><i class="fas fa-users"></i></div><div><h3 class="mb-0 fw-bold" id="kpi-inside">--</h3><small class="text-muted">Aforo Actual</small></div></div></div></div>
        <div class="col-md-3"><div class="card h-100"><div class="card-body d-flex align-items-center"><div class="display-4 text-danger me-3"><i class="fas fa-exclamation-triangle"></i></div><div><h3 class="mb-0 fw-bold" id="kpi-alertas">--</h3><small class="text-muted">Alertas Hoy</small></div></div></div></div>
        <div class="col-md-3"><div class="card h-100 bg-primary text-white"><div class="card-body text-center d-flex flex-column justify-content-center"><h5 class="mb-2"><i class="fas fa-brain me-2"></i>IA Analítica</h5><button onclick="openRep()" class="btn btn-outline-light fw-bold rounded-pill">Generar Informe</button></div></div></div>
    </div>
    <div class="row">
        <div class="col-lg-4 mb-4">
            <div class="card h-100 shadow border-0">
                <div class="card-header border-bottom border-secondary bg-transparent"><h5 class="mb-0 fw-bold text-info">Último Acceso</h5></div>
                <div class="card-body text-center d-flex flex-column justify-content-center p-0" id="live-monitor">
                    <div class="spinner-border text-primary" role="status"></div><p class="mt-2 text-muted">Esperando detección...</p>
                </div>
                <div class="card-footer text-center bg-transparent border-top border-secondary"><span id="cam-stat" class="badge bg-secondary">Conectando...</span></div>
            </div>
        </div>
        <div class="col-lg-8">
            <div class="card h-100 shadow-sm border-0">
                <div class="card-header border-bottom border-secondary bg-transparent d-flex justify-content-between"><h5 class="mb-0 fw-bold text-info">Bitácora</h5><span class="badge bg-success">En Vivo</span></div>
                <div class="table-responsive"><table class="table table-hover align-middle mb-0"><thead class="table-light"><tr><th>Hora</th><th>Evidencia</th><th>Usuario</th><th>Estado</th><th>Score</th></tr></thead><tbody id="logBody"></tbody></table></div>
            </div>
        </div>
    </div>
    <script>
        let lastId=0;
        function update(){
            fetch('/api/live_data').then(r=>r.json()).then(d=>{
                document.getElementById('kpi-total').innerText=d.total_usuarios;
                document.getElementById('kpi-inside').innerText=d.people_inside;
                document.getElementById('kpi-alertas').innerText=d.alertas_hoy;
                let st=document.getElementById('cam-stat');
                if(d.camera_online){ st.className='badge bg-success'; st.innerText='ONLINE'; } 
                else{ st.className='badge bg-danger'; st.innerText='OFFLINE'; }

                if(d.event_trigger){ document.body.className = d.event_trigger==='ALERTA'?'flash-red':'flash-green'; setTimeout(()=>document.body.className='',1000); }

                if(d.logs.length>0){
                    let l=d.logs[0];
                    if(l.id!==lastId){
                        lastId=l.id;
                        let c=l.nombre==='Desconocido'?'danger':(l.tipo==='ENTRADA'?'success':'secondary');
                        let ico=l.nombre==='Desconocido'?'user-secret':'user-check';
                        document.getElementById('live-monitor').innerHTML=`<div class="position-relative animate-pop mb-3"><img src="/${l.foto_evidencia}" class="img-fluid rounded border border-4 border-${c}" style="max-height:220px;width:100%;object-fit:cover;"><span class="position-absolute top-0 end-0 badge bg-${c} m-2">${l.confianza||'0%'}</span></div><h3 class="text-${c} fw-bold mb-0">${l.nombre}</h3><p class="text-muted mb-2">${l.timestamp}</p><div class="alert alert-${c} fw-bold py-2 w-100 mb-0"><i class="fas fa-${ico} me-2"></i>${l.tipo}</div>`;
                    }
                    let rows='';
                    d.logs.forEach(r=>{
                        let c=r.nombre==='Desconocido'?'danger':'white';
                        let b=r.nombre==='Desconocido'?'<span class="badge bg-danger">ALERTA</span>':(r.tipo==='ENTRADA'?'<span class="badge bg-success">ENTRADA</span>':'<span class="badge bg-secondary">SALIDA</span>');
                        rows+=`<tr style="cursor:pointer" onclick="showEv('${r.foto_evidencia}','${r.foto_original||''}','${r.nombre}','${r.confianza}','${r.timestamp.split(' ')[1]}')"><td class="fw-bold text-muted ps-3">${r.timestamp.split(' ')[1].substring(0,5)}</td><td><img src="/${r.foto_evidencia}" class="img-log"></td><td class="fw-bold text-${c}">${r.nombre}</td><td>${b}</td><td><small class="fw-bold text-muted">${r.confianza||'0%'}</small></td></tr>`;
                    });
                    document.getElementById('logBody').innerHTML=rows;
                }
            });
        }
        setInterval(update,2500); update();
    </script>
    """), url=ESP32_STREAM_URL)


@app.route('/api/live_data')
def api_live_data():
    c = get_db();
    logs = [dict(r) for r in c.execute(
        "SELECT r.*, u.foto_path as foto_original FROM registros r LEFT JOIN usuarios u ON r.usuario_id=u.id ORDER BY r.id DESC LIMIT 8").fetchall()]
    tot = c.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0]
    h = datetime.date.today().isoformat()
    al = c.execute(f"SELECT COUNT(*) FROM registros WHERE nombre='Desconocido' AND date(timestamp)='{h}'").fetchone()[0]
    c.close()
    trig = system_state['last_event_type'];
    system_state['last_event_type'] = None
    return jsonify({
        "logs": logs, "total_usuarios": tot, "people_inside": system_state['people_inside'], "alertas_hoy": al,
        "camera_online": system_state['camera_online'],
        "high_security_mode": False,
        "event_trigger": trig
    })


@app.route('/api/gemini_report')
def api_gem_rep():
    if not session.get('logged_in'): return jsonify({"status": "error", "msg": "No auth"})
    try:
        return jsonify({"status": "ok", "html": markdown.markdown(consultar_gemini_reporte())})
    except Exception as e:
        return jsonify({"status": "error", "msg": str(e)})


@app.route('/api/chat_ia', methods=['POST'])
def api_chat():
    if not session.get('logged_in'): return jsonify({"respuesta": "Login required"})
    data = request.json
    respuesta = consultar_gemini_chat(data.get('pregunta', ''))
    import markdown
    return jsonify({"respuesta": markdown.markdown(respuesta)})


@app.route('/api/analyze_vision', methods=['POST'])
def api_vis():
    if not session.get('logged_in'): return jsonify({"status": "error"})
    try:
        path = os.path.join(os.getcwd(), request.json.get('path'))
        return jsonify({"status": "ok", "html": markdown.markdown(analizar_vision(path))})
    except Exception as e:
        return jsonify({"status": "error", "msg": str(e)})


@app.route('/usuarios')
def usuarios():
    if not session.get('logged_in'): return redirect('/login')
    c = get_db();
    l = c.execute("SELECT * FROM usuarios ORDER BY id DESC").fetchall();
    c.close()
    html = """<div class="row"><div class="col-md-5"><div class="card shadow border-primary mb-3"><div class="card-header bg-primary text-white fw-bold"><i class="fas fa-user-plus me-2"></i>Registrar</div><div class="card-body text-center"><div class="mb-2"><div class="hud-container"><img id="live" src="{{url}}" style="width:100%;"><div class="hud-overlay"><div class="hud-line"></div><div class="hud-text ht-top">SYSTEM: ONLINE</div></div></div></div><div id="prev" class="d-none mb-2"><img id="prevImg" class="img-fluid rounded border border-success"></div><button onclick="snap()" class="btn btn-warning w-100 fw-bold mb-3"><i class="fas fa-camera"></i> CAPTURAR</button><form action="/crear_usuario" method="post"><input type="hidden" name="temp_foto" id="tf"><div class="form-floating mb-2"><input name="nombre" class="form-control bg-dark text-white border-secondary" id="fName" required placeholder="Nombre"><label for="fName">Nombre</label></div><div class="form-floating mb-2"><input name="codigo" class="form-control bg-dark text-white border-secondary" id="fCode" placeholder="Código"><label for="fCode">Código</label></div><button class="btn btn-success w-100 fw-bold" id="btnG" disabled>GUARDAR</button></form></div></div></div><div class="col-md-7"><div class="card shadow border-0 h-100"><div class="card-header border-bottom border-secondary bg-transparent d-flex justify-content-between align-items-center"><h5 class="mb-0 text-primary fw-bold"><i class="fas fa-address-book me-2"></i>Directorio</h5><div class="input-group input-group-sm w-50"><span class="input-group-text bg-dark text-muted border-secondary"><i class="fas fa-search"></i></span><input type="text" id="searchUser" class="form-control bg-dark text-white border-secondary" placeholder="Buscar..." onkeyup="filterUsers()"></div></div><div class="card-body p-0" style="max-height:600px;overflow-y:auto;"><table class="table table-hover align-middle mb-0"><thead class="table-light"><tr><th class="ps-3">Foto</th><th>Estudiante</th><th class="text-end pe-3">Acción</th></tr></thead><tbody id="userTable">{% for u in lista %}<tr><td class="ps-3"><img src="/{{u['foto_path']}}" class="img-avatar-circle"></td><td><strong class="d-block text-white">{{u['nombre']}}</strong><small class="text-muted">{{u['codigo']}}</small></td><td class="text-end pe-3"><a href="#" class="btn btn-outline-danger btn-sm rounded-circle" onclick="confirmDelUser('/borrar/{{u['id']}}')"><i class="fas fa-trash"></i></a></td></tr>{% endfor %}</tbody></table></div></div></div></div><script>function snap(){fetch('/api/capturar_temp').then(r=>r.json()).then(d=>{if(d.status==='ok'){document.getElementById('prevImg').src='/'+d.path;document.getElementById('prev').classList.remove('d-none');document.getElementById('tf').value=d.path;document.getElementById('btnG').disabled=false}else Swal.fire('Error',d.msg,'error')})} function filterUsers(){let v=document.getElementById('searchUser').value.toLowerCase();let tr=document.querySelectorAll('#userTable tr');tr.forEach(r=>{r.style.display=r.innerText.toLowerCase().includes(v)?'':'none'})}</script>"""
    return render_template_string(BASE_HTML.replace('{% block content %}{% endblock %}', html), lista=l,
                                  url=ESP32_STREAM_URL)


@app.route('/api/capturar_temp')
def cap_tmp():
    try:
        r = requests.get(ESP32_CAPTURE_URL, timeout=5)
        if r.status_code == 200:
            p = os.path.join(TEMP_FOLDER, f"t_{int(time.time())}.jpg")
            with open(p, 'wb') as f: f.write(r.content)
            return jsonify({"status": "ok", "path": p})
        return jsonify({"status": "error", "msg": "Busy"})
    except Exception as e:
        return jsonify({"status": "error", "msg": str(e)})


@app.route('/crear_usuario', methods=['POST'])
def crear():
    try:
        enc = face_recognition.face_encodings(face_recognition.load_image_file(request.form['temp_foto']))
        if enc:
            p = os.path.join(UPLOAD_FOLDER, f"u_{int(time.time())}.jpg")
            os.rename(request.form['temp_foto'], p)
            c = get_db();
            c.execute("INSERT INTO usuarios (nombre,codigo,foto_path,encoding) VALUES (?,?,?,?)",
                      (request.form['nombre'], request.form['codigo'], p, enc[0].tobytes()));
            c.commit();
            c.close();
            flash("Usuario registrado con éxito.", "success")
        else:
            flash("No se detectó rostro claro.", "warning")
    except Exception as e:
        flash(str(e), "danger")
    return redirect('/usuarios')


@app.route('/borrar/<int:id>')
def borrar(id):
    if not session.get('logged_in'): return redirect('/login')
    c = get_db();
    c.execute("DELETE FROM usuarios WHERE id=?", (id,));
    c.commit();
    c.close();
    return redirect('/usuarios')


@app.route('/exportar')
def exportar():
    start = request.args.get('start')
    end = request.args.get('end')
    c = get_db()
    if start and end:
        d = c.execute("SELECT * FROM registros WHERE date(timestamp) BETWEEN ? AND ? ORDER BY id DESC",
                      (start, end)).fetchall()
    else:
        d = c.execute("SELECT * FROM registros ORDER BY id DESC").fetchall()
    c.close()
    o = io.StringIO();
    w = csv.writer(o);
    w.writerow(['ID', 'Fecha', 'Nombre', 'Tipo', 'Confianza']);
    [w.writerow([x['id'], x['timestamp'], x['nombre'], x['tipo'], x['confianza']]) for x in d]
    o.seek(0);
    return Response(o.getvalue().encode('utf-8-sig'), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment;filename=Reporte_{start or 'Total'}.csv"})


@app.route('/limpiar_historial')
def limpiar(): c = get_db(); c.execute("DELETE FROM registros"); c.commit(); c.close(); update_counters(); flash(
    "Historial borrado.", "success"); return redirect('/')


@app.route('/backup_db')
def backup(): return send_file(DB_FILE, as_attachment=True)


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        c = get_db();
        u = c.execute("SELECT * FROM admins WHERE username=?", (request.form['user'],)).fetchone();
        c.close()
        if u and check_password_hash(u['password'], request.form['pass']): session['logged_in'] = True; return redirect(
            '/')
        flash("Credenciales inválidas", "danger")
    return render_template_string(BASE_HTML.replace('{% block content %}{% endblock %}',
                                                    '<div class="row justify-content-center mt-5"><div class="col-md-4"><div class="card shadow border-0"><div class="card-body p-4"><h4 class="text-center mb-4 text-info">Acceso Admin</h4><form method="post"><input name="user" class="form-control bg-dark text-white border-secondary mb-3" placeholder="Usuario"><input type="password" name="pass" class="form-control bg-dark text-white border-secondary mb-3" placeholder="Contraseña"><button class="btn btn-primary w-100 fw-bold">INGRESAR</button></form></div></div></div></div>'))


@app.route('/logout')
def logout(): session.clear(); return redirect('/')


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True, use_reloader=False)