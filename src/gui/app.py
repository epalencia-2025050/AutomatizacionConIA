"""Local web dashboard for the SAT invoice automation."""
import json
import logging
import os
import re
import subprocess
import sys
import threading
import webbrowser
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from src.orchestrator import Orchestrator
from src.utils.logger import setup_logger

STATIC_ASSETS = {
    "/agente": (Path(__file__).with_name("agente.html"), "text/html; charset=utf-8"),
    "/cuentas": (Path(__file__).with_name("cuentas.html"), "text/html; charset=utf-8"),
    "/": (Path(__file__).with_name("index.html"), "text/html; charset=utf-8"),
    "/consulta": (Path(__file__).with_name("consulta.html"), "text/html; charset=utf-8"),
    "/facturas": (Path(__file__).with_name("facturas.html"), "text/html; charset=utf-8"),
    "/styles.css": (Path(__file__).with_name("styles.css"), "text/css; charset=utf-8"),
    "/app.js": (Path(__file__).with_name("app.js"), "application/javascript; charset=utf-8"),
}
LOG = logging.getLogger(__name__)
ACCESS_PROMPT = threading.Lock()


class AccessPromptError(PermissionError):
    pass


def local_access(code, challenge):
    from src.agent.company import companies
    if (os.name != "nt" or os.getenv("FEL_SERVER") == "1" or
            not re.fullmatch(r"[0-9]{8}", challenge)):
        raise PermissionError
    company = companies().get(code)
    if not company:
        raise AccessPromptError("Empresa local desconocida. Usa el código configurado en este equipo.")
    if not ACCESS_PROMPT.acquire(blocking=False):
        raise AccessPromptError("Ya hay una confirmación abierta. Búscala con Alt + Tab.")
    try:
        dialog = """
import tkinter as tk
from tkinter import simpledialog
import sys
root = tk.Tk()
root.title('FEL · Confirmación local')
root.geometry('1x1+60+60')
root.attributes('-topmost', True)
root.update()
def foreground():
    for child in root.winfo_children():
        child.attributes('-topmost', True)
        child.lift()
        child.focus_force()
        if hasattr(child, 'entry'):
            child.entry.focus_force()
root.after(250,foreground)
answer = simpledialog.askstring('FEL · Autorizar acceso de Operación',
    'Empresa: ' + sys.argv[1] + '\\nSolo si tú solicitaste la clave en este equipo,'
    '\\nescribe el código de 8 dígitos del panel local.\\nLa página recibirá tu clave de Operación.',
    parent=root)
print(answer or '')
"""
        result = subprocess.run([sys.executable, "-I", "-c", dialog, company.code],
                                timeout=90, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise AccessPromptError("Windows no pudo abrir la confirmación. Usa la clave de Operación en Acceso.")
        if not result.stdout.strip():
            raise AccessPromptError("Confirmación cancelada. Pulsa Obtener mi clave para volver a intentarlo.")
        if result.stdout.strip() != challenge.encode():
            raise AccessPromptError("El código no coincide. Vuelve a intentarlo con los ocho dígitos nuevos del panel.")
        token = company.secret("OPERATOR")
        if company.role(token) != "OPERATOR":
            raise PermissionError
        from src.agent.store import database, audit
        with database(company) as db:
            audit(db, "LOCAL", "acceso autorizado", "OPERATOR")
        return token
    finally:
        ACCESS_PROMPT.release()
COMPANY_FILE = Path(__file__).resolve().parents[2] / "config/empresas.yaml"
VALID_ACTIONS = {"download", "process", "upload", "retry", "report"}
VALID_STATES = {"DESCARGADA", "VALIDADA", "PENDIENTE_SUBIDA",
                "SUBIDA", "ERROR"}


class DashboardState:
    def __init__(self, portal_url: str):
        self.portal_url = portal_url
        self.lock = threading.Lock()
        self.running = False
        self.task = ""
        self.message = "Listo para iniciar. No se ha iniciado ninguna descarga."
        self.result = None
        self.logs = deque(maxlen=150)
        self.log_number = 0

    _NOISE_PREFIXES = (
        "BD lista en",
        "DOM de resultados",
        "DOM del área",
        "DOM de diagnóstico",
        "Frame del formulario",
        "Operando en iframe",
        "Menú lateral abierto",
        "Sesión guardada en",
        "Archivo de sesión eliminado",
        "Cookies del navegador",
        "Backup de hoy ya existe",
        "Validando sesión contra",
        "Reutilizando sesión guardada",
        "HTTP ",
    )

    def add_log(self, record: logging.LogRecord) -> None:
        raw = record.getMessage()
        if record.levelno < logging.WARNING and any(
                raw.startswith(p) for p in self._NOISE_PREFIXES):
            return
        msg = self._format_record(record)
        if not msg:
            return
        with self.lock:
            if self.logs and self.logs[-1]["message"] == msg:
                return
            self.log_number += 1
            self.logs.append({
                "id": self.log_number,
                "time": datetime.fromtimestamp(record.created).strftime("%H:%M:%S"),
                "level": record.levelname,
                "message": msg,
            })

    @staticmethod
    def _format_record(record: logging.LogRecord) -> str:
        text = record.getMessage().strip()
        # Ocultar rutas absolutas de Windows/Unix dejando solo el nombre del archivo
        text = re.sub(
            r"[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n']+\\)*([^\\/:*?\"<>|\r\n']+)",
            r"\1",
            text,
        )
        # Ocultar URLs con parámetros técnicos (ej. tokens o claves en querystring)
        text = re.sub(r"https?://\S+", "portal en línea", text)
        return text

    def snapshot(self, after_id: int = 0) -> dict:
        with self.lock:
            return {
                "running": self.running,
                "task": self.task,
                "message": self.message,
                "result": self.result,
                "logs": [entry for entry in self.logs if entry["id"] > after_id],
                "last_log_id": self.log_number,
                "portal_url": self.portal_url,
            }


class DashboardLogHandler(logging.Handler):
    def __init__(self, state: DashboardState):
        super().__init__(logging.INFO)
        self.state = state

    def emit(self, record: logging.LogRecord) -> None:
        self.state.add_log(record)


class Dashboard:
    def __init__(self):
        setup_logger()
        self.orchestrator = Orchestrator()
        self.state = DashboardState(
            self.orchestrator.settings["sat"]["portal_url"])
        self.log_handler = DashboardLogHandler(self.state)
        logging.getLogger().addHandler(self.log_handler)

    def start_task(self, payload: dict) -> None:
        action = payload.get("action")
        if not isinstance(action, str) or action not in VALID_ACTIONS:
            raise ValueError("Acción no válida.")
        date_from = self._validate_date(payload.get("dateFrom"), "fecha inicial")
        date_to = self._validate_date(payload.get("dateTo"), "fecha final")
        if date_from and date_to:
            if datetime.strptime(date_from, "%d/%m/%Y") > datetime.strptime(
                    date_to, "%d/%m/%Y"):
                raise ValueError("La fecha inicial debe ser anterior a la fecha final.")
        headless = payload.get("headless", False)
        if not isinstance(headless, bool):
            raise ValueError("El valor de ejecución sin ventana no es válido.")

        with self.state.lock:
            if self.state.running:
                raise RuntimeError("Ya hay una tarea en ejecución.")
            self.state.running = True
            self.state.task = action
            self.state.message = self._task_label(action)
            self.state.result = None

        worker = threading.Thread(
            target=self._run_task,
            args=(action, date_from, date_to, headless),
            daemon=True,
        )
        try:
            worker.start()
        except RuntimeError:
            with self.state.lock:
                self.state.running = False
                self.state.task = ""
                self.state.message = "No se pudo iniciar la tarea."
            raise

    @staticmethod
    def _validate_date(value, label: str) -> str | None:
        if value in (None, ""):
            return None
        if not isinstance(value, str):
            raise ValueError(f"La {label} no tiene el formato dd/mm/aaaa.")
        if not re.fullmatch(r"\d{2}/\d{2}/\d{4}", value):
            raise ValueError(f"La {label} debe tener formato dd/mm/aaaa.")
        try:
            datetime.strptime(value, "%d/%m/%Y")
        except ValueError as exc:
            raise ValueError(f"La {label} debe tener formato dd/mm/aaaa.") from exc
        return value

    @staticmethod
    def _task_label(action: str) -> str:
        return {
            "download": "Consultando SAT y descargando comprobantes…",
            "process": "Procesando XML descargados…",
            "upload": "Enviando facturas al destino…",
            "retry": "Reprocesando facturas con error…",
            "report": "Generando reporte…",
        }[action]

    def _run_task(self, action: str, date_from: str | None,
                  date_to: str | None, headless: bool) -> None:
        try:
            orchestrator = Orchestrator()
            orchestrator.settings.setdefault("sat", {})["headless"] = headless
            orchestrator.settings.setdefault("destination", {})\
                .setdefault("browser", {})["headless"] = headless
            if action == "download":
                result = orchestrator.run(date_from=date_from, date_to=date_to)
            elif action == "process":
                result = orchestrator.run(solo_procesar=True)
            elif action == "upload":
                result = orchestrator.run(solo_subir=True)
            elif action == "retry":
                result = {"archivos_reprocesados":
                          orchestrator.reprocesar_errores()}
            else:
                result = {"reporte": str(orchestrator.generar_reporte())}
            message = "Tarea completada correctamente."
            LOG.info("%s Resultado: %s", message, result)
            with self.state.lock:
                self.state.result = result
                self.state.message = message
        except Exception as exc:
            LOG.exception("La tarea %s terminó con error.", action)
            with self.state.lock:
                self.state.result = {"error": str(exc)}
                self.state.message = f"La tarea terminó con error: {exc}"
        finally:
            with self.state.lock:
                self.state.running = False

    def list_invoices(self, query: str, state_filter: str) -> list[dict]:
        if state_filter and state_filter not in VALID_STATES:
            raise ValueError("Filtro de estado no válido.")
        from src.database.repository import Repository

        repository = Repository(self.orchestrator.db_path)
        try:
            sql = ("SELECT fecha_emision, nit_emisor, nombre_emisor, total, "
                   "estado, uuid FROM facturas")
            clauses = []
            params = []
            if state_filter:
                clauses.append("estado = ?")
                params.append(state_filter)
            if query:
                search = f"%{query}%"
                clauses.append(
                    "(uuid LIKE ? OR nombre_emisor LIKE ? OR nit_emisor LIKE ? "
                    "OR fecha_emision LIKE ?)")
                params.extend((search, search, search, search))
            if clauses:
                sql += " WHERE " + " AND ".join(clauses)
            sql += " ORDER BY id DESC LIMIT 200"
            return [dict(row) for row in repository.conn.execute(
                sql, params).fetchall()]
        finally:
            repository.close()


def make_handler(dashboard: Dashboard, account_manager=None, queue_runner=None):
    from src.agent.accounts import AccountManager, SequentialQueueRunner

    accounts_mgr = account_manager or AccountManager()
    seq_runner = queue_runner or SequentialQueueRunner(accounts_mgr)

    class RequestHandler(BaseHTTPRequestHandler):
        server_version = "SATDashboard"
        sys_version = ""

        def do_GET(self) -> None:
            if not self._host_is_local():
                self._json(403, {"error": "Host no permitido."})
                return
            parsed = urlsplit(self.path)
            if parsed.path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
                return
            if parsed.path == "/api/agent/setup":
                self._json(200, {"configured": COMPANY_FILE.exists()})
                return
            if parsed.path == "/api/accounts":
                self._json(200, {
                    "accounts": accounts_mgr.list_accounts(),
                    "master": accounts_mgr.get_master(),
                })
                return
            if parsed.path == "/api/accounts/queue":
                self._json(200, seq_runner.snapshot())
                return
            if COMPANY_FILE.exists() and dashboard is None and parsed.path not in ("/agente", "/cuentas", "/styles.css", "/app.js"):
                if parsed.path.startswith("/api/"):
                    self._json(403, {"error": "Usa el agente con tu rol de empresa."})
                    return
                parsed = urlsplit("/agente")
            if parsed.path in STATIC_ASSETS:
                asset_path, content_type = STATIC_ASSETS[parsed.path]
                try:
                    content = asset_path.read_bytes()
                except OSError:
                    LOG.exception("No se pudo leer el recurso %s.", asset_path.name)
                    self._json(500, {"error": "No se pudo cargar el recurso web."})
                    return
                self._send(200, content, content_type)
            elif dashboard is None:
                self._json(403, {"error": "Reinicia el servidor tras cambiar la configuración."})
            elif parsed.path == "/api/status":
                params = parse_qs(parsed.query)
                try:
                    after_id = max(0, int(params.get("after", ["0"])[0]))
                except ValueError:
                    self._json(400, {"error": "Parámetro de registro no válido."})
                    return
                self._json(200, dashboard.state.snapshot(after_id))
            elif parsed.path == "/api/invoices":
                params = parse_qs(parsed.query)
                try:
                    invoices = dashboard.list_invoices(
                        params.get("q", [""])[0][:120],
                        params.get("state", [""])[0])
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
                    return
                except Exception:
                    LOG.exception("No se pudieron consultar las facturas.")
                    self._json(500, {"error": "No se pudieron consultar las facturas."})
                    return
                self._json(200, {"invoices": invoices})
            else:
                self._json(404, {"error": "Recurso no encontrado."})

        def do_POST(self) -> None:
            if not self._host_is_local():
                self._json(403, {"error": "Host no permitido."})
                return
            route = urlsplit(self.path).path
            if route not in ("/api/tasks", "/api/agent", "/api/fel", "/api/local-access", "/api/accounts"):
                self._json(404, {"error": "Recurso no encontrado."})
                return
            origin = self.headers.get("Origin")
            if origin and origin != f"http://{self.headers.get('Host')}":
                self._json(403, {"error": "Origen de solicitud no permitido."})
                return
            if self.headers.get_content_type() != "application/json":
                self._json(415, {"error": "Se requiere una solicitud JSON."})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 1 or length > 16384:
                    raise ValueError("Tamaño de solicitud no válido.")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("El cuerpo de la solicitud debe ser un objeto.")
                if route == "/api/local-access":
                    try:
                        if (not origin or not self._host_is_local() or self.client_address[0] != "127.0.0.1"
                                or self.headers.get("Sec-Fetch-Site") != "same-origin"):
                            raise AccessPromptError("Abre http://127.0.0.1:8765/agente directamente en Edge o Chrome.")
                        token = local_access(payload["code"], payload["challenge"])
                    except AccessPromptError as exc:
                        self._json(403, {"error":str(exc)})
                    except subprocess.TimeoutExpired:
                        self._json(403, {"error":"Pasaron 90 segundos. Pulsa Obtener mi clave para recibir otro código."})
                    except Exception:
                        self._json(403, {"error":"Acceso no autorizado. Revisa la empresa y confirma el código en Windows."})
                    else:
                        self._json(200, {"token":token})
                    return
                if route == "/api/accounts":
                    action = str(payload.get("action") or "").strip().lower()
                    try:
                        if action == "save":
                            out = accounts_mgr.save_account(payload)
                            self._json(200, out)
                        elif action == "save_master":
                            out = accounts_mgr.save_master(payload)
                            self._json(200, out)
                        elif action == "test_master":
                            out = accounts_mgr.test_master(payload)
                            self._json(200 if out.get("ok") else 400, out)
                        elif action == "import_master":
                            out = accounts_mgr.import_from_master()
                            self._json(200, out)
                        elif action == "toggle":
                            out = accounts_mgr.set_enabled(
                                str(payload.get("code") or ""),
                                bool(payload.get("enabled")),
                            )
                            self._json(200, out)
                        elif action == "test":
                            out = accounts_mgr.test_connection(payload)
                            self._json(200 if out.get("ok") else 400, out)
                        elif action == "delete":
                            out = accounts_mgr.delete_account(
                                str(payload.get("code") or ""),
                                confirm_step1=bool(payload.get("confirm_step1")),
                                confirm_step2=bool(payload.get("confirm_step2")),
                                confirm_code=str(payload.get("confirm_code") or ""),
                            )
                            self._json(200, out)
                        elif action == "run_all":
                            from datetime import date as _date
                            s_val = _date.fromisoformat(payload["start"]) if payload.get("start") else None
                            e_val = _date.fromisoformat(payload["end"]) if payload.get("end") else None
                            out = seq_runner.start_background(
                                mode=str(payload.get("mode") or "sync"),
                                start=s_val, end=e_val,
                            )
                            self._json(202, out)
                        else:
                            self._json(400, {"error": f"Acción no soportada: {action!r}"})
                    except ValueError as exc:
                        self._json(400, {"error": str(exc)})
                    except RuntimeError as exc:
                        self._json(409, {"error": str(exc)})
                    except Exception:
                        LOG.exception("Error procesando /api/accounts (%s).", action)
                        self._json(500, {"error": "No se pudo completar la operación."})
                    return
                if route in ("/api/agent","/api/fel"):
                    from src.agent.chat import chat
                    try:
                        auth = self.headers.get("Authorization", "")
                        if not auth.startswith("Bearer "):
                            raise PermissionError
                        if route == "/api/fel":
                            from src.agent.web import dispatch
                            result = dispatch(payload, auth[7:])
                        else:
                            result = chat(payload["code"], auth[7:], payload["message"])
                    except PermissionError:
                        self._json(403, {"error": "Comprueba la empresa, la configuración y tu rol."})
                    except (ValueError, KeyError, TypeError):
                        self._json(400, {"error": "Revisa la instrucción, fechas y configuración."})
                    except Exception:
                        self._json(409, {"error": "Operación sin confirmar. Consulta el historial."})
                    else:
                        self._json(200, result)
                    return
                if COMPANY_FILE.exists() or dashboard is None:
                    self._json(403, {"error": "Usa el agente con tu rol de empresa."})
                    return
                dashboard.start_task(payload)
            except (ValueError, json.JSONDecodeError) as exc:
                self._json(400, {"error": str(exc)})
                return
            except RuntimeError as exc:
                self._json(409, {"error": str(exc)})
                return
            except Exception:
                LOG.exception("No se pudo iniciar la tarea solicitada.")
                self._json(500, {"error": "No se pudo iniciar la tarea."})
                return
            self._json(202, {"message": "Tarea iniciada."})

        def _json(self, status: int, data: dict) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _host_is_local(self) -> bool:
            host = self.headers.get("Host", "").lower()
            port = self.server.server_port
            return host in {f"127.0.0.1:{port}", f"localhost:{port}"}

        def _send(self, status: int, content: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                "script-src 'self' 'unsafe-inline'; connect-src 'self'; "
                "base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, fmt: str, *args) -> None:
            LOG.debug("HTTP %s - %s", self.address_string(), fmt % args)

    return RequestHandler


def main() -> None:
    dashboard = Dashboard()
    try:
        server = ThreadingHTTPServer(
            ("127.0.0.1", 8765), make_handler(dashboard))
    except OSError:
        LOG.warning("El puerto 8765 no está disponible; buscando un puerto local.")
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(dashboard))
    server.daemon_threads = True
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Panel web disponible en {url}. Presiona Ctrl+C para cerrar.")
    if not webbrowser.open_new_tab(url):
        LOG.error("No se pudo abrir el navegador automáticamente.")
        print(f"Abre manualmente esta dirección: {url}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrando el panel web.")
    finally:
        server.server_close()
        if dashboard:
            logging.getLogger().removeHandler(dashboard.log_handler)
