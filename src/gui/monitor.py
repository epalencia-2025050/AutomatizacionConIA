"""Panel de progreso en vivo para las corridas de automatización.

Ventana Tkinter pequeña que muestra:
  - PASO ACTUAL (grande, arriba)
  - historial cronológico de los pasos con colores
    (verde = éxito, naranja = aviso, rojo = error)

Se alimenta de los mismos logs del robot (logging): un Handler
publica cada línea a una cola y la ventana la consume cada 300 ms,
así no interfiere con la corrida ni bloquea el robot.

Uso (desde main.py):
    iniciar_panel()   # abre la ventana en un hilo daemon; se puede cerrar
"""
import logging
import queue
import threading
import time
from datetime import datetime

# ------------------------------------------------------------------ #
#  PASOS AMIGABLES: mapa frase del log -> texto para el usuario
# ------------------------------------------------------------------ #
MAPA_PASOS = (
    ("=== INICIO ===", "Iniciando proceso"),
    ("Backup", "Verificando respaldo de la BD"),
    ("Reutilizando sesión", "Reutilizando sesión guardada"),
    ("Validando sesión", "Validando sesión en el portal"),
    ("Enviando credenciales", "Enviando credenciales al SAT"),
    ("Autenticación exitosa", "Autenticación exitosa"),
    ("Sesión activa vigente", "Sesión vigente (sin login)"),
    ("re-login completo", "App del DTE venció: re-login automático"),
    ("Re-login automático completado", "Re-login automático completado"),
    ("Menú lateral abierto", "Menú lateral abierto"),
    ("Frame del formulario", "Formulario de consulta localizado"),
    ("Formulario Consultar DTE visible", "Formulario de consulta visible"),
    ("Formulario Consultar DTE alcanzado",
     "Formulario de Consulta DTE alcanzado"),
    ("Operando en iframe", "Operando en el formulario (iframe)"),
    ("Tipo de operación quedó", "Tipo de operación aplicado"),
    ("Fechas en formato del portal", "Escribiendo fechas del rango"),
    ("escrita (fill directo)", "Fecha escrita"),
    ("escrita (teclado", "Fecha escrita (teclado)"),
    ("escrita (eventos JS)", "Fecha escrita (JS)"),
    ("Diálogo del SAT tras Buscar", "El SAT respondió con un mensaje"),
    ("La consulta no devolvió filas",
     "Consulta realizada: sin resultados en el rango"),
    ("DTE leídos", "Facturas encontradas en la tabla"),
    ("Descargado", "Descargando documento"),
    ("Procesamiento", "Procesando XML en la base de datos"),
    ("Reporte generado", "Reporte CSV generado"),
    ("reintentando en", "Reintentando con espera"),
    ("falló (intento", "Fallo transitorio - se reintenta solo"),
    ("=== FIN ===", "Proceso terminado"),
)


def paso_amigable(mensaje: str) -> str:
    """Traduce una línea del log al texto amigable del panel."""
    for clave, etiqueta in MAPA_PASOS:
        if clave in mensaje:
            return etiqueta
    return mensaje


def color_de(nivel: int, mensaje: str) -> str:
    """Etiqueta de color según severidad y contenido."""
    if nivel >= logging.ERROR:
        return "rojo"
    if nivel >= logging.WARNING:
        return "naranja"
    if any(k in mensaje for k in ("exitosa", "Descargado", "generado",
                                  "=== FIN ===", "alcanzado", "vigente",
                                  "completado")):
        return "verde"
    return "gris"


class PasoMonitor(logging.Handler):
    """Handler de logging que publica cada línea a la cola del panel."""

    def __init__(self, cola: queue.Queue):
        super().__init__(level=logging.INFO)
        self.cola = cola

    def emit(self, record: logging.LogRecord) -> None:
        try:
            mensaje = record.getMessage()
        except Exception:
            return
        self.cola.put({
            "nivel": record.levelno,
            "logger": record.name,
            "mensaje": mensaje,
            "ts": time.time(),
        })


def iniciar_panel(activar: bool = True) -> None:
    """Abre la ventana de progreso en un hilo daemon (no bloquea)."""
    if not activar:
        return
    try:
        import tkinter as tk
        from tkinter.scrolledtext import ScrolledText
    except Exception:      # sin Tkinter (server sin GUI): no romper la corrida
        logging.getLogger(__name__).debug(
            "Panel de progreso desactivado (sin Tkinter)")
        return

    cola: queue.Queue = queue.Queue()
    handler = PasoMonitor(cola)
    # IMPORTANTE: configurar el logging de la app ANTES de acoplar el
    # panel. Si el handler del panel se acopla primero, setup_logger()
    # ve handlers existentes y se salta (consola/archivo nunca se
    # configuran y el nivel raíz queda WARNING filtrando los INFO).
    try:
        from src.utils.logger import setup_logger
        setup_logger()
    except Exception:
        pass
    logging.getLogger().addHandler(handler)

    def correr_ventana():
        root = tk.Tk()
        root.title("Progreso — DTE SAT Guatemala")
        root.geometry("480x540")
        root.attributes("-topmost", True)
        try:
            root.iconbitmap(default=None)
        except Exception:
            pass

        tk.Label(root, text="PASO ACTUAL", fg="#7f8c8d",
                 font=("Segoe UI", 9, "bold")).pack(pady=(10, 0))
        paso = tk.Label(root, text="Esperando el primer paso",
                        wraplength=440, justify="center",
                        fg="#2c3e50", font=("Segoe UI", 12, "bold"))
        paso.pack(pady=(0, 8), padx=10)

        historial = ScrolledText(root, height=20, width=58, wrap="word",
                                 font=("Consolas", 9), state="disabled",
                                 bg="#fbfcfd")
        historial.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        for tag, col in (("verde", "#1e7d32"), ("naranja", "#d17b0f"),
                         ("rojo", "#c0392b"), ("gris", "#2c3e50")):
            historial.tag_configure(tag, foreground=col)

        def drenar():
            """Consume la cola y refresca la ventana (solo en el hilo Tk)."""
            actualizado = False
            while True:
                try:
                    evento = cola.get_nowait()
                except queue.Empty:
                    break
                msg = evento["mensaje"]
                etiqueta = paso_amigable(msg)
                paso.config(text=etiqueta)
                tag = color_de(evento["nivel"], msg)
                hora = datetime.fromtimestamp(evento["ts"])\
                    .strftime("%H:%M:%S")
                historial.config(state="normal")
                historial.insert("end", f"{hora}  {etiqueta}\n", tag)
                historial.see("end")
                historial.config(state="disabled")
                actualizado = True
            if actualizado:
                pass
            root.after(300, drenar)

        root.after(300, drenar)
        root.protocol("WM_DELETE_WINDOW", root.destroy)
        root.mainloop()

    hilo = threading.Thread(target=correr_ventana, daemon=True,
                            name="panel-progreso")
    hilo.start()
