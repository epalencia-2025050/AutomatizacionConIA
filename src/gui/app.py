"""Local web dashboard for the SAT invoice automation."""
import json
import logging
import re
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
    "/": (Path(__file__).with_name("index.html"), "text/html; charset=utf-8"),
    "/consulta": (Path(__file__).with_name("consulta.html"), "text/html; charset=utf-8"),
    "/facturas": (Path(__file__).with_name("facturas.html"), "text/html; charset=utf-8"),
    "/revision": (Path(__file__).with_name("revision.html"), "text/html; charset=utf-8"),
    "/styles.css": (Path(__file__).with_name("styles.css"), "text/css; charset=utf-8"),
    "/app.js": (Path(__file__).with_name("app.js"), "application/javascript; charset=utf-8"),
}
LOG = logging.getLogger(__name__)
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

    def add_log(self, record: logging.LogRecord) -> None:
        with self.lock:
            self.log_number += 1
            self.logs.append({
                "id": self.log_number,
                "time": datetime.fromtimestamp(record.created).strftime("%H:%M:%S"),
                "level": record.levelname,
                "message": self._format_record(record),
            })

    @staticmethod
    def _format_record(record: logging.LogRecord) -> str:
        return record.getMessage()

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

    def get_summary(self) -> dict:
        from src.database.repository import Repository

        repository = Repository(self.orchestrator.db_path)
        try:
            por_estado = repository.resumen()
            revision = repository.listar_items_revision(limite=1000)
            categorias = repository.listar_categorias(solo_activas=True)
            return {
                "facturas_por_estado": por_estado,
                "items_pendientes_revision": len(revision),
                "categorias_activas": len(categorias),
            }
        finally:
            repository.close()

    def list_categories(self) -> list[dict]:
        from src.database.repository import Repository

        repository = Repository(self.orchestrator.db_path)
        try:
            return repository.listar_categorias(solo_activas=True)
        finally:
            repository.close()

    def upsert_category(self, payload: dict) -> int:
        codigo = str(payload.get("codigo") or "").strip().upper()
        nombre = str(payload.get("nombre") or "").strip()
        if not codigo or not nombre:
            raise ValueError("Los campos 'codigo' y 'nombre' son obligatorios.")
        cuenta_code = str(payload.get("cuenta_odoo_code") or "").strip() or None
        cuenta_id = payload.get("cuenta_odoo_id")
        cuenta_id = int(cuenta_id) if cuenta_id not in (None, "") else None
        descripcion = str(payload.get("descripcion") or "").strip() or None

        from src.database.repository import Repository

        repository = Repository(self.orchestrator.db_path)
        try:
            return repository.upsert_categoria(
                codigo=codigo, nombre=nombre,
                cuenta_odoo_code=cuenta_code,
                cuenta_odoo_id=cuenta_id,
                descripcion=descripcion,
            )
        finally:
            repository.close()

    def list_revision_items(self) -> dict:
        from src.database.repository import Repository

        repository = Repository(self.orchestrator.db_path)
        try:
            return {
                "items": repository.listar_items_revision(limite=200),
                "categorias": repository.listar_categorias(solo_activas=True),
            }
        finally:
            repository.close()

    def approve_revision_item(self, payload: dict) -> None:
        item_id = payload.get("item_id")
        categoria_id = payload.get("categoria_id")
        if item_id in (None, "") or categoria_id in (None, ""):
            raise ValueError("Los campos 'item_id' y 'categoria_id' son obligatorios.")
        guardar_regla = bool(payload.get("guardar_regla", True))
        aplicar_proveedor = bool(payload.get("aplicar_a_proveedor", False))

        from src.classification import HybridClassifier
        from src.database.repository import Repository

        repository = Repository(self.orchestrator.db_path)
        try:
            engine = HybridClassifier(repository, self.orchestrator.settings)
            engine.aprobar_y_aprender(
                int(item_id), int(categoria_id),
                guardar_regla=guardar_regla,
                aplicar_a_proveedor=aplicar_proveedor,
            )
        finally:
            repository.close()


def make_handler(dashboard: Dashboard):
    class RequestHandler(BaseHTTPRequestHandler):
        server_version = "SATDashboard"
        sys_version = ""

        def do_GET(self) -> None:
            if not self._host_is_local():
                self._json(403, {"error": "Host no permitido."})
                return
            parsed = urlsplit(self.path)
            if parsed.path in STATIC_ASSETS:
                asset_path, content_type = STATIC_ASSETS[parsed.path]
                try:
                    content = asset_path.read_bytes()
                except OSError:
                    LOG.exception("No se pudo leer el recurso %s.", asset_path.name)
                    self._json(500, {"error": "No se pudo cargar el recurso web."})
                    return
                self._send(200, content, content_type)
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
            elif parsed.path == "/api/resumen":
                try:
                    self._json(200, dashboard.get_summary())
                except Exception:
                    LOG.exception("No se pudo generar el resumen.")
                    self._json(500, {"error": "No se pudo generar el resumen."})
            elif parsed.path == "/api/categorias":
                try:
                    self._json(200, {"categorias": dashboard.list_categories()})
                except Exception:
                    LOG.exception("No se pudieron consultar las categorías.")
                    self._json(500, {"error": "No se pudieron consultar las categorías."})
            elif parsed.path == "/api/revision":
                try:
                    self._json(200, dashboard.list_revision_items())
                except Exception:
                    LOG.exception("No se pudieron consultar los ítems en revisión.")
                    self._json(500, {"error": "No se pudieron consultar los ítems en revisión."})
            else:
                self._json(404, {"error": "Recurso no encontrado."})

        def do_POST(self) -> None:
            if not self._host_is_local():
                self._json(403, {"error": "Host no permitido."})
                return
            path = urlsplit(self.path).path
            if path not in ("/api/tasks", "/api/categorias", "/api/revision/aprobar"):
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
                if path == "/api/tasks":
                    dashboard.start_task(payload)
                    self._json(202, {"message": "Tarea iniciada."})
                elif path == "/api/categorias":
                    cat_id = dashboard.upsert_category(payload)
                    self._json(200, {"id": cat_id, "message": "Categoría guardada."})
                elif path == "/api/revision/aprobar":
                    dashboard.approve_revision_item(payload)
                    self._json(200, {"message": "Ítem aprobado y regla aprendida."})
            except (ValueError, json.JSONDecodeError) as exc:
                self._json(400, {"error": str(exc)})
                return
            except RuntimeError as exc:
                self._json(409, {"error": str(exc)})
                return
            except Exception:
                LOG.exception("Error procesando POST %s.", path)
                self._json(500, {"error": "No se pudo completar la operación."})
                return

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
        logging.getLogger().removeHandler(dashboard.log_handler)
