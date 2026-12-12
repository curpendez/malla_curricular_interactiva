/* Login: presentación y eventos en JavaScript; contraseñas/sesiones en Python. */
(() => {
  'use strict';
  const esLocal =
    window.location.hostname === '127.0.0.1' || window.location.hostname === 'localhost';
  const BASE_API = esLocal ? 'http://127.0.0.1:5050' : window.location.origin;
  const API = `${BASE_API}/api/auth`;
  const $ = id => document.getElementById(id);
  let registro = false;
  const DOMINIO_INSTITUCIONAL = '@uamv.edu.ni';
  const normalizarCorreo = value => {
    const limpio = String(value || '').trim().toLowerCase();
    if (!limpio) return '';
    return limpio.includes('@') ? limpio : `${limpio}${DOMINIO_INSTITUCIONAL}`;
  };
  const emailRegistroValido = value => /^[^\s@]+@uamv\.edu\.ni$/i.test(String(value || '').trim().toLowerCase());
  const emailLoginValido = value => /^[^\s@]+@uamv\.edu\.ni$/i.test(normalizarCorreo(value));

  function mostrarMensaje(texto, tipo = 'error') {
    const el = $('feedback');
    el.textContent = texto;
    el.classList.toggle('info', tipo === 'info');
    el.classList.toggle('hidden', !texto);
  }

  function cambiarModo(crear) {
    registro = crear;
    $('nameField').classList.toggle('hidden', !crear);
    $('passwordHint').classList.toggle('hidden', !crear);
    $('forgotPassword').classList.toggle('hidden', crear);
    $('formTitle').textContent = crear ? 'Crear Cuenta' : 'Iniciar Sesión';
    $('submitBtn').textContent = crear ? 'Crear cuenta' : 'Ingresar';
    $('accountPrompt').textContent = crear ? '¿Ya tienes una cuenta?' : '¿Aún no tienes una cuenta?';
    $('switchMode').textContent = crear ? 'Iniciar sesión' : 'Crear cuenta';
    const correoInput = $('correo');
    const emailHelp = $('emailHelp');
    if (correoInput) correoInput.placeholder = crear ? 'usuario@uamv.edu.ni' : 'usuario o usuario@uamv.edu.ni';
    if (emailHelp) emailHelp.textContent = crear ? 'Obligatorio incluir @uamv.edu.ni al crear tu cuenta' : 'Escribe tu usuario o correo institucional (@uamv.edu.ni es opcional)';
    $('nombre').required = crear;
    $('clave').autocomplete = crear ? 'new-password' : 'current-password';
    $('clave').value = '';
    mostrarMensaje('');
  }

  $('switchMode').addEventListener('click', () => cambiarModo(!registro));

  $('showPassword').addEventListener('click', () => {
    const visible = $('clave').type === 'text';
    $('clave').type = visible ? 'password' : 'text';
    $('showPassword').setAttribute('aria-pressed', String(!visible));
    $('showPassword').setAttribute('aria-label', visible ? 'Mostrar contraseña' : 'Ocultar contraseña');
  });

  $('forgotPassword').addEventListener('click', () => mostrarMensaje(
    esLocal
      ? 'La recuperación automática de contraseñas aún no está disponible en esta versión local. Contacta al administrador del proyecto para recuperar el acceso.'
      : 'La recuperación automática de contraseñas aún no está disponible. Contacta al administrador del proyecto para recuperar el acceso.',
    'info'
  ));

  $('authForm').addEventListener('submit', async event => {
    event.preventDefault();
    const correoBruto = $('correo').value.trim().toLowerCase();
    const correo = registro ? correoBruto : normalizarCorreo(correoBruto);
    const clave = $('clave').value;
    if (registro && !emailRegistroValido(correoBruto)) return mostrarMensaje('Para crear tu cuenta debes escribir tu correo completo terminado en @uamv.edu.ni.');
    if (!registro && !emailLoginValido(correoBruto)) return mostrarMensaje('Introduce tu usuario institucional o tu correo terminado en @uamv.edu.ni.');
    if (!clave) return mostrarMensaje('Introduce tu contraseña.');
    if (registro && (clave.length < 6 || clave.length > 128)) return mostrarMensaje('Tu contraseña debe tener entre 6 y 128 caracteres.');
    const payload = {correo, clave};
    if (registro) payload.nombre = $('nombre').value.trim();
    if (registro && payload.nombre.length < 2) return mostrarMensaje('Escribe tu nombre completo.');

    $('submitBtn').disabled = true;
    mostrarMensaje('');
    try {
      const response = await fetch(`${API}/${registro ? 'registro' : 'login'}`, {
        method: 'POST',
        credentials: 'include',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload)
      });

      const rawText = await response.text();
      let data = {};
      let esJson = false;
      try {
        if (rawText) {
          data = JSON.parse(rawText);
          esJson = true;
        }
      } catch {
        data = {};
      }

      if (!response.ok) {
        throw new Error(data.error || `Error ${response.status} al completar el acceso.`);
      }
      if (!esJson) {
        throw new Error('El servidor no devolvió una respuesta JSON válida. Revisa la configuración de /api en Vercel.');
      }

      location.replace('./index.html');
    } catch (err) {
      mostrarMensaje(err instanceof TypeError
        ? (esLocal
            ? 'No hay conexión con Python. Ejecuta python3 servidor.py y abre Go Live en http://127.0.0.1:5500.'
            : 'No se pudo conectar con el servidor en línea. Intenta de nuevo en unos momentos.')
        : err.message);
    } finally {
      $('submitBtn').disabled = false;
    }
  });

  if (!new URLSearchParams(location.search).has('relogin')) {
    fetch(API + '/me', {credentials: 'include', cache: 'no-store'}).then(response => {
      if (response.ok) location.replace('./index.html');
    }).catch(() => {});
  }
})();