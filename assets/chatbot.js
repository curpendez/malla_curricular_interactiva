(() => {
  'use strict';

  const API_CHAT = ((location.hostname==='127.0.0.1'||location.hostname==='localhost')?'http://127.0.0.1:5050':'')+'/api/chat';
  const STORE_KEY = 'rutaAcademica.v3.local';
  const API_KEY_STORAGE = 'rutaAcademica.geminiKey';

  const history = [];
  let isOpen = false;
  let showKeyBar = false;
  let sending = false;

  // Estilos para reconocimiento de voz y síntesis opcional
  const voiceStyle = document.createElement('style');
  voiceStyle.textContent = `
    .ra-chat-mic {
      display: inline-flex; align-items: center; justify-content: center;
      width: 38px; height: 38px; flex: 0 0 38px; border-radius: 10px;
      border: 1px solid rgba(15, 23, 42, 0.14); background: #fff; color: #0f172a;
      cursor: pointer; transition: all .18s ease;
    }
    .ra-chat-mic:hover { background: #f1f5f9; }
    .ra-chat-mic.listening {
      background: #dc2626; border-color: #dc2626; color: #fff;
      box-shadow: 0 0 0 4px rgba(220, 38, 38, 0.22);
      animation: raMicPulse 1.2s infinite;
    }
    .ra-chat-mic svg { width: 17px; height: 17px; }
    .ra-chat-icon-btn.voice-on { opacity: 1; background: rgba(255,255,255,0.22); border-radius: 8px; }
    @keyframes raMicPulse {
      0%, 100% { transform: scale(1); }
      50% { transform: scale(1.06); }
    }
  `;
  document.head.appendChild(voiceStyle);

  // Inyectar interfaz flotante de forma autónoma
  const container = document.createElement('div');
  container.id = 'ra-chatbot-root';
  container.innerHTML = `
    <button type="button" class="ra-chat-fab" id="raChatFab" aria-label="Abrir asistente académico" title="Asistente Académico IA">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
        <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>
      </svg>
    </button>
    <section class="ra-chat-panel" id="raChatPanel" aria-label="Asistente Académico">
      <header class="ra-chat-header">
        <div>
          <h3>Asistente Ruta Académica</h3>
          <small>Consulta libre sobre tu malla, notas y requisitos</small>
        </div>
        <div class="ra-chat-header-actions">
          <button type="button" class="ra-chat-icon-btn" id="raChatVoiceToggle" title="Activar/desactivar respuestas por voz">🔇</button>
          <button type="button" class="ra-chat-icon-btn" id="raChatKeyToggle" title="Configurar API Key">🔑</button>
          <button type="button" class="ra-chat-icon-btn" id="raChatClose" title="Cerrar">✕</button>
        </div>
      </header>
      <div class="ra-chat-keybar" id="raChatKeyBar" hidden>
        <input type="password" id="raChatApiKey" placeholder="Pega tu Gemini API Key (opcional si está en el servidor)">
      </div>
      <div class="ra-chat-messages" id="raChatMessages" role="log" aria-live="polite">
        <div class="ra-chat-msg bot">Hola. Leo tu plan de estudios, materias aprobadas y prerrequisitos en tiempo real. Pregúntame lo que necesites sobre tu carrera.</div>
      </div>
      <form class="ra-chat-form" id="raChatForm">
        <input type="text" id="raChatInput" autocomplete="off" placeholder="Escribe o dicta tu orden..." required>
        <button type="button" class="ra-chat-mic" id="raChatMic" title="Dictar por voz" aria-label="Dictar por voz">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"/>
            <path d="M19 10v2a7 7 0 0 1-14 0v-2"/>
            <line x1="12" y1="19" x2="12" y2="23"/>
            <line x1="8" y1="23" x2="16" y2="23"/>
          </svg>
        </button>
        <button type="submit" class="ra-chat-send" id="raChatSend">Enviar</button>
      </form>
    </section>
  `;
  document.body.appendChild(container);

  const fab = document.getElementById('raChatFab');
  const panel = document.getElementById('raChatPanel');
  const closeBtn = document.getElementById('raChatClose');
  const keyToggle = document.getElementById('raChatKeyToggle');
  const keyBar = document.getElementById('raChatKeyBar');
  const keyInput = document.getElementById('raChatApiKey');
  const messagesBox = document.getElementById('raChatMessages');
  const form = document.getElementById('raChatForm');
  const input = document.getElementById('raChatInput');
  const sendBtn = document.getElementById('raChatSend');
  const micBtn = document.getElementById('raChatMic');
  const voiceToggle = document.getElementById('raChatVoiceToggle');

  const VOICE_OUT_KEY = 'rutaAcademica.voiceReply';
  let voiceReplyEnabled = false;
  try { voiceReplyEnabled = localStorage.getItem(VOICE_OUT_KEY) === '1'; } catch {}

  function refreshVoiceToggle() {
    if (!voiceToggle) return;
    voiceToggle.textContent = voiceReplyEnabled ? '🔊' : '🔇';
    voiceToggle.classList.toggle('voice-on', voiceReplyEnabled);
  }
  refreshVoiceToggle();

  voiceToggle?.addEventListener('click', () => {
    voiceReplyEnabled = !voiceReplyEnabled;
    try { localStorage.setItem(VOICE_OUT_KEY, voiceReplyEnabled ? '1' : '0'); } catch {}
    if (!voiceReplyEnabled && 'speechSynthesis' in window) window.speechSynthesis.cancel();
    refreshVoiceToggle();
  });

  function speakBotReply(text) {
    if (!voiceReplyEnabled || !('speechSynthesis' in window) || !text) return;
    try {
      window.speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(String(text));
      u.lang = 'es-NI';
      u.rate = 1.03;
      window.speechSynthesis.speak(u);
    } catch {}
  }

  // Grabación de voz con MediaRecorder (compatible con iOS Safari, Android y escritorio sin bloqueos)
  let mediaRecorder = null;
  let mediaStream = null;
  let audioChunks = [];
  let listening = false;
  let maxTimer = null;

  const soportaAudio = Boolean(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && typeof MediaRecorder !== 'undefined');
  if (!soportaAudio && micBtn) {
    micBtn.style.display = 'none';
  } else if (micBtn) {
    const setListeningUI = (active) => {
      listening = active;
      micBtn.classList.toggle('listening', active);
      micBtn.title = active ? 'Detener y enviar audio' : 'Grabar nota de voz';
      input.placeholder = active ? 'Grabando... toca el micrófono para enviar' : 'Escribe o graba tu orden...';
    };

    const limpiarMicrofono = () => {
      if (maxTimer) { clearTimeout(maxTimer); maxTimer = null; }
      if (mediaStream) {
        mediaStream.getTracks().forEach((t) => { try { t.stop(); } catch {} });
        mediaStream = null;
      }
      mediaRecorder = null;
      setListeningUI(false);
    };

    const elegirMimeAudio = () => {
      const opciones = ['audio/mp4', 'audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus'];
      if (typeof MediaRecorder.isTypeSupported === 'function') {
        for (const m of opciones) {
          if (MediaRecorder.isTypeSupported(m)) return m;
        }
      }
      return '';
    };

    const iniciarGrabacion = async () => {
      if ('speechSynthesis' in window && window.speechSynthesis.speaking) {
        window.speechSynthesis.cancel();
      }
      try {
        mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      } catch {
        appendMessage('Permite el acceso al micrófono en tu navegador para enviar comandos por voz.', 'bot');
        return;
      }

      audioChunks = [];
      const mimeElegido = elegirMimeAudio();
      try {
        const opts = mimeElegido ? { mimeType: mimeElegido, audioBitsPerSecond: 32000 } : { audioBitsPerSecond: 32000 };
        mediaRecorder = new MediaRecorder(mediaStream, opts);
      } catch {
        mediaRecorder = new MediaRecorder(mediaStream);
      }

      mediaRecorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) audioChunks.push(ev.data);
      };

      mediaRecorder.onstop = () => {
        const mimeFinal = (mediaRecorder && mediaRecorder.mimeType) || mimeElegido || 'audio/mp4';
        const blob = new Blob(audioChunks, { type: mimeFinal });
        audioChunks = [];
        limpiarMicrofono();
        if (!blob.size || blob.size < 400) return;

        const reader = new FileReader();
        reader.onloadend = () => {
          const dataUrl = String(reader.result || '');
          const base64 = dataUrl.includes(',') ? dataUrl.split(',')[1] : '';
          if (base64) enviarAlAgente({ text: '', audioBase64: base64, audioMime: mimeFinal });
        };
        reader.readAsDataURL(blob);
      };

      mediaRecorder.onerror = () => {
        limpiarMicrofono();
        appendMessage('No se pudo grabar el audio. Intenta de nuevo.', 'bot');
      };

      mediaRecorder.start();
      setListeningUI(true);
      maxTimer = setTimeout(() => {
        if (mediaRecorder && mediaRecorder.state === 'recording') {
          try { mediaRecorder.stop(); } catch { limpiarMicrofono(); }
        }
      }, 45000);
    };

    micBtn.addEventListener('click', () => {
      if (sending) return;
      if (listening && mediaRecorder && mediaRecorder.state === 'recording') {
        try { mediaRecorder.stop(); } catch { limpiarMicrofono(); }
      } else {
        iniciarGrabacion();
      }
    });
  }

  try {
    keyInput.value = localStorage.getItem(API_KEY_STORAGE) || '';
  } catch {}

  keyInput.addEventListener('input', () => {
    try { localStorage.setItem(API_KEY_STORAGE, keyInput.value.trim()); } catch {}
  });

  function togglePanel(force) {
    isOpen = typeof force === 'boolean' ? force : !isOpen;
    panel.classList.toggle('open', isOpen);
    if (isOpen) setTimeout(() => input.focus(), 100);
  }

  fab.addEventListener('click', () => togglePanel());
  closeBtn.addEventListener('click', () => togglePanel(false));
  keyToggle.addEventListener('click', () => {
    showKeyBar = !showKeyBar;
    keyBar.hidden = !showKeyBar;
    if (showKeyBar) keyInput.focus();
  });

  function appendMessage(text, sender, isTyping = false) {
    const div = document.createElement('div');
    div.className = `ra-chat-msg ${sender}${isTyping ? ' typing' : ''}`;
    div.textContent = text;
    messagesBox.appendChild(div);
    messagesBox.scrollTop = messagesBox.scrollHeight;
    return div;
  }

  function getLiveAcademicState() {
    // Prioriza el estado vivo en localStorage; si no existe usa el bootstrap del servidor
    try {
      const raw = localStorage.getItem(STORE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') return parsed;
      }
    } catch {}
    if (window.RutaBootstrapState && typeof window.RutaBootstrapState === 'object') {
      return window.RutaBootstrapState;
    }
    return null;
  }

  async function enviarAlAgente({ text = '', audioBase64 = '', audioMime = '' }) {
    if (sending) return;
    const cleanText = String(text || '').trim();
    if (!cleanText && !audioBase64) return;

    const etiquetaUsuario = cleanText || '🎤 Transcribiendo audio...';
    const userMsgEl = appendMessage(etiquetaUsuario, 'user');
    const typingEl = appendMessage(audioBase64 ? 'Escuchando tu audio y analizando tu malla...' : 'Analizando tu malla académica...', 'bot', true);

    sending = true;
    sendBtn.disabled = true;
    if (micBtn) micBtn.disabled = true;

    try {
      const response = await fetch(API_CHAT, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          mensaje: cleanText,
          audio: audioBase64,
          audioMime: audioMime,
          historial: history,
          state: getLiveAcademicState(),
          apiKey: keyInput.value.trim()
        })
      });

      const data = await response.json();
      typingEl.remove();

      if (!response.ok || !data.ok) {
        appendMessage(data.error || 'Ocurrió un error al consultar el asistente.', 'bot');
        return;
      }

      const debeRecargar = Boolean(data.accion);
      if (data.state && typeof data.state === 'object') {
        try {
          localStorage.setItem(STORE_KEY, JSON.stringify(data.state));
          window.RutaBootstrapState = data.state;
        } catch {}
      }
      const textoUsuarioFinal = (data.transcripcion && String(data.transcripcion).trim()) || cleanText || '🎤 Nota de voz enviada';
      if (audioBase64 && userMsgEl) {
        userMsgEl.textContent = data.transcripcion ? `🎤 ${String(data.transcripcion).trim()}` : '🎤 Nota de voz enviada';
      }
      appendMessage(data.respuesta, 'bot');
      speakBotReply(data.respuesta);
      const listaAcc = data.accion?.tipo === 'lote' ? (data.accion.acciones || []) : (data.accion ? [data.accion] : []);
      const pidePdf = listaAcc.some((a) => a?.tipo === 'exportar_pdf');
      if (debeRecargar && data.state && typeof window.aplicarEstadoChatbot === 'function') {
        window.aplicarEstadoChatbot(data.state, data.accion);
      }
      if (pidePdf) {
        if (typeof window.exportPlanPDF === 'function') {
          window.exportPlanPDF();
        } else {
          const pdfUrl = ((location.hostname==='127.0.0.1'||location.hostname==='localhost')?'http://127.0.0.1:5050':'')+'/api/exportar-pdf';
          fetch(pdfUrl, { credentials: 'include' })
            .then((r) => r.ok ? r.blob() : Promise.reject(new Error('No se pudo generar el PDF')))
            .then((blob) => {
              const urlObj = URL.createObjectURL(blob);
              const a = document.createElement('a');
              a.href = urlObj;
              a.download = 'ruta-academica-reporte.pdf';
              document.body.appendChild(a);
              a.click();
              a.remove();
              setTimeout(() => URL.revokeObjectURL(urlObj), 2000);
            })
            .catch(() => {
              appendMessage('No pude descargar el PDF automáticamente. Revisa que hayas iniciado sesión.', 'bot');
            });
        }
      }
      history.push({ role: 'user', text: textoUsuarioFinal });
      history.push({ role: 'model', text: data.respuesta });
    } catch (err) {
      typingEl.remove();
      appendMessage('No se pudo conectar con servidor.py (puerto 5000). Verifica que el backend esté encendido y hayas iniciado sesión.', 'bot');
    } finally {
      sending = false;
      sendBtn.disabled = false;
      if (micBtn) micBtn.disabled = false;
      input.focus();
    }
  }

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text || sending) return;
    input.value = '';
    enviarAlAgente({ text });
  });
})();