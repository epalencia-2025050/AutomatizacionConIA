# Automatización de Facturas DTE (SAT Guatemala → Odoo)

**Servidor Linux con Docker.** Sigue [la guía de despliegue web](SERVIDOR.md) para usar el portal HTTPS, los usuarios por empresa y el procesador permanente. El servidor utiliza su propia base de datos. Las instrucciones de escritorio que siguen quedan para la instalación anterior.

Para el agente multiempresa con chat, calendario semanal y corte mensual, consulta el [manual FEL](MANUAL_FEL.md). Las instrucciones siguientes corresponden al flujo anterior de una empresa. No programes ambos para las mismas facturas.

Herramienta local para **descargar facturas electrónicas (DTE) desde la Agencia Virtual del SAT Guatemala**, validar sus archivos XML en una base de datos local y **subirlas automáticamente a Odoo** en borrador (evitando duplicados).

---

## ¿Qué hace este sistema?

1. **Consulta y descarga del SAT:** Abre el portal de Agencia Virtual, inicia sesión (con soporte para código 2FA) y descarga los XML/PDF del rango de fechas que elijas.
2. **Procesa y valida:** Lee cada XML, extrae emisor, NIT, fecha, total y UUID, valida los datos y los guarda en una base de datos local SQLite (`data/automatizacion.db`).
3. **Envía a Odoo (API XML-RPC):** Crea el proveedor si no existe, registra la factura de proveedor en borrador (`account.move`), adjunta los archivos y verifica por UUID que **nunca se duplique**.
4. **Reportes y respaldos automáticos:** Genera un reporte CSV en `data/reports/` por cada corrida y guarda un respaldo diario de la base de datos en `data/backups/`.

---

## Requisitos previos

- **Python 3.10 o superior** instalado.
- Acceso a **Agencia Virtual SAT Guatemala** (NIT, contraseña y tu app de autenticación 2FA).
- Una instancia de **Odoo** con la app de **Contabilidad / Facturación** activa.

---

## 1. Instalación paso a paso

Abre una terminal (PowerShell en Windows) dentro de la carpeta del proyecto y ejecuta:

```bash
# 1. Crear entorno virtual
python -m venv venv

# 2. Activar entorno virtual (Windows PowerShell)
.\venv\Scripts\Activate.ps1

# 3. Instalar dependencias
pip install -r requirements.txt

# 4. Instalar el navegador Chromium para Playwright
playwright install chromium
```

---

## 2. Configuración

### A. Archivo `.env` (tus credenciales privadas)
Crea un archivo llamado `.env` en la raíz del proyecto (junto a `main.py`) con este formato:

```env
# --- SAT Guatemala (Agencia Virtual) ---
SAT_NIT=tu_nit_sin_guiones
SAT_PASSWORD=tu_clave_de_agencia_virtual

# --- Odoo (API XML-RPC) ---
DEST_USER=tu_correo_de_odoo
DEST_PASSWORD=tu_contraseña_o_api_key_de_odoo
DEST_DB=nombre_de_tu_bd_odoo

# --- Correo (Opcional, solo si activas notificaciones) ---
MAIL_USER=
MAIL_PASS=
MAIL_TO=
```

> **Importante:** Nunca subas tu archivo `.env` a GitHub (ya está protegido en `.gitignore`).
> Si tu usuario de Odoo tiene verificación en dos pasos (2FA), genera una **Clave API** dentro de Odoo (*Mi Perfil → Seguridad de la cuenta → Nueva clave API*) y pégala en `DEST_PASSWORD`.

### B. Archivo `config/settings.yaml`
Verifica la sección `destination:` en `config/settings.yaml` para apuntar a tu instancia de Odoo:

```yaml
destination:
  habilitado: true
  url: "https://tu-instancia.odoo.com"
  modulo: "odoo_xmlrpc"
  xmlrpc:
    db: "nombre_de_tu_bd_odoo"
    crear_partner: true   # crea el proveedor en Odoo si no existe
    publicar: false       # false = queda en borrador para revisión humana
```

---

## 3. Cómo usar el panel web (forma recomendada)

Con el entorno virtual activado, ejecuta:

```bash
python main.py
```

Esto iniciará el servidor local y abrirá el panel en tu navegador en **`http://127.0.0.1:8765`**.
*(Mantén la ventana de la consola abierta mientras uses el panel; presiona `Ctrl + C` cuando quieras cerrarlo.)*

> **Seguridad:** Al abrir el panel **no se descarga ni se envía nada automáticamente**. Todo inicia únicamente cuando pulsas un botón y confirmas.

### Secciones del panel

1. **Resumen (`/`)**
   - Muestra el conteo en tiempo real de facturas registradas, validadas, pendientes de envío y con error, además de la actividad reciente.
2. **Consultar y descargar (`/consulta`)**
   - Elige **Fecha inicial** y **Fecha final**, y usa los botones según lo que necesites:
     - **Iniciar descargas:** Consulta el SAT, descarga XML/PDF, procesa los archivos y envía a Odoo. *(Si el SAT pide código 2FA, ingrésalo en la ventana de Chromium que se abre; la sesión se guarda para futuras corridas.)*
     - **Procesar XML:** Procesa únicamente los archivos ya descargados en `data/downloads/`.
     - **Enviar pendientes:** Sube a Odoo las facturas que ya están validadas en la base de datos local (sin volver a entrar al SAT).
     - **Reprocesar errores:** Reintenta archivos que hayan fallado anteriormente.
     - **Generar reporte CSV:** Exporta el resumen actual a `data/reports/`.
3. **Facturas registradas (`/facturas`)**
   - Buscador por UUID, emisor o NIT, filtro por estado (`VALIDADA`, `SUBIDA`, `ERROR`, etc.) y clic en cualquier UUID para copiarlo al portapapeles.

---

## 4. Uso desde consola (opcional)

Si prefieres ejecutar tareas directamente desde la terminal sin abrir el panel web:

```bash
# Descargar, procesar y subir un rango de fechas específico
python main.py --date-from 01/12/2026 --date-to 08/12/2026

# Solo consultar el SAT sin descargar archivos (modo prueba)
python main.py --dry-run

# Solo procesar los XML ya descargados
python main.py --solo-procesar

# Solo subir a Odoo las facturas pendientes
python main.py --solo-subir

# Ejecutar sin mostrar la ventana del navegador (útil para tareas programadas)
python main.py --headless
```

### Programar ejecución diaria en Windows
El proyecto incluye scripts en `tools/` para automatizar una corrida diaria a las 08:00:
```bat
tools\programar_tarea_diaria.bat
tools\desprogramar_tarea.bat
```

---

## 5. Preguntas y problemas frecuentes

- **¿El SAT me pide código 2FA cada vez?**
  Solo la primera vez o cuando expira la sesión. El sistema guarda la sesión en `storage/sat_av_state.json` para reutilizarla automáticamente.
- **¿Se pueden duplicar facturas en Odoo si pulso "Enviar pendientes" dos veces?**
  No. Antes de crear cualquier factura, el bot consulta en Odoo si ya existe un registro con `ref = UUID`. Si ya existe, la omite y la marca como `SUBIDA`.
- **Cambié las credenciales en `.env` y sigue dando error:**
  Verifica que el archivo esté en la raíz del proyecto (junto a `main.py`) y sin espacios alrededor del `=`. Si el panel ya estaba abierto, reinicia `python main.py`.
- **¿Dónde quedan los reportes y backups?**
  - Reportes CSV: `data/reports/reporte_YYYYMMDD_HHMM.csv`
  - Respaldos de BD: `data/backups/automatizacion_YYYYMMDD.db` (conserva los últimos 30 días)
