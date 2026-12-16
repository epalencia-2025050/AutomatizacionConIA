# Agente FEL para Guatemala

Para Linux utiliza [SERVIDOR.md](SERVIDOR.md). Los pasos de Windows en este manual corresponden al modo de escritorio.

## Bandeja web

Abre el panel con `.\.venv\Scripts\python.exe main.py --gui`. Para recuperar el acceso de operación ya creado, ejecuta `.\.venv\Scripts\python.exe -m src.agent.setup_reader EMPRESA --operator` en la cuenta Windows autorizada. Pega la clave en Acceso y pulsa Abrir bandeja. En Conexiones puedes guardar SAT, verificar la instancia de Odoo y configurar unidades e IVA. Conserva la autenticación multifactor en la ventana de SAT. El panel es exclusivo de este equipo. Antes de procesar datos reales usa una ubicación FEL_DATA privada fuera de OneDrive, igual para todas las ejecuciones, migrando la base existente con el servicio detenido.

Selecciona el período y pulsa Descargar y analizar. El botón solicita XML y los PDF que ofrezca la consulta. El análisis de Gemini usa descripciones y, para buscar equivalencias, nombres y categorías de candidatos. Confirma que se permite ese tratamiento de datos. La clasificación Bien, Servicio o Revisar es informativa. El XML determina los valores. Ver abre el detalle, permite descargar los originales y muestra la coincidencia del catálogo por separado. Si falta la conexión con Odoo, puedes analizar sin catálogo. Una vez verificado Odoo, vuelve a analizar antes de enviar.

Crear borrador en Odoo vuelve a consultar el catálogo y comprueba duplicados. Cada línea conserva la descripción FEL y vincula el producto mediante su ID. Se preservan los nombres seguros de los adjuntos cuando se proporcionan. Si faltan o no son válidos, se usa el UUID con su extensión. Los PDF por lote requieren que el UUID sea identificable en el nombre. Ante un PDF sin verificar se conserva el XML y se muestra el aviso. La selección de fechas de la bandeja no ejecuta una subida. Las sincronizaciones completas del chat y del calendario son independientes y pueden crear borradores si la subida está habilitada.

## Activación en Windows

Ejecutar `.\.venv\Scripts\python.exe -m src.agent.activate EMPRESA` para volver a abrir el formulario privado. Permite copiar claves de rol, guardar el acceso SAT, comprobar el NIT en Odoo y verificar los ID contables. Probar primero las descargas y los borradores en pruebas. Para registrar la tarea desde la misma cuenta ejecutar `.\tools\programar_agente.ps1`. La aplicación admite descargas individuales y lotes ZIP con comprobación de receptor y UUID frente a cada página. El selector de paginación y el indicador de consulta vacía se obtuvieron de capturas locales y necesitan validación en vivo.

## Estado y diagnóstico

Implementación de desarrollo en Python 3.10 o posterior. Se comprobó el servidor configurado mediante el método público version de Odoo. Devolvió saas~19.3+e. La edición Enterprise y una versión pública accesible no demuestran que el plan contratado permita consultar o crear registros. [Odoo documenta la restricción de API en los planes gratuitos y Standard](https://www.odoo.com/documentation/19.0/developer/reference/external_rpc_api.html). Hace falta una cuenta de pruebas autorizada. La conexión XML-RPC se eligió por compatibilidad con el código existente y debe migrarse antes de su retirada en Odoo Online.

La [documentación de FEL de la SAT](https://portal.sat.gob.gt/portal/descarga/6524/factura-electronica-fel/25541/fel-proceso-general-2.pdf) describe la consulta y descarga XML. No se confirmó un servicio oficial autorizado de descarga masiva de recibidos para esta empresa. Verificar las condiciones de uso antes de habilitar Playwright.

El proyecto inicial disponía de un panel HTTP local, Python, PyYAML, Playwright, lxml, Pydantic, SQLite, pytest, procesamiento por cabecera, destino web/XML-RPC, respaldos, reportes CSV y correo. No se encontró implementación de chat ni cliente de IA. El proceso anterior usa credenciales y sesiones globales, reduce la factura a una sola línea, admite adjuntos fallidos y originalmente permitía contabilizar. Se eliminó la opción de contabilizar del conector XML-RPC. Se corrigió la simulación de version que generaba cinco fallos iniciales.

**Riesgo de exposición.** Hay bases SQLite, CSV y capturas HTML ya rastreadas por Git. Revisar su acceso, contenido e historial antes de compartir el repositorio. Las exclusiones nuevas no retiran archivos ya rastreados. No se modificó el historial ni se migraron registros antiguos. Antes del cambio, reconciliar los UUID del sistema anterior y de Odoo. El agente consulta Odoo por UUID o referencia del proveedor, pero no puede identificar una factura existente sin esos identificadores.

## Flujo y archivos

```mermaid
flowchart TD
    Chat[Panel local y rol] --> Lock[Bloqueo por empresa]
    Task[Programador de Windows] --> Plan[Calendario de Guatemala y última fecha]
    Plan --> Lock
    Lock --> SAT[Agencia Virtual con Playwright]
    SAT -->|MFA| Stop[Esperar reanudación autorizada]
    Stop --> Chat
    SAT --> Pending[XML por fecha y ejecución]
    Pending --> FEL[Validación de receptor, UUID, líneas y totales]
    FEL -->|Error| Err[Errores y revisión]
    FEL --> Check[Control de duplicados SQLite]
    Check --> Catalog[Catálogo Odoo y equivalencias por proveedor]
    Catalog --> Match[Reglas y Claude opcional]
    Match -->|Ambigüedad| Queue[Productos no encontrados]
    Queue --> Draft
    Match --> Draft[Revisar duplicados y crear solo borrador]
    Draft --> Verify[Releer importes y comprobar adjunto XML]
    Verify -->|Diferencia| Err
    Verify --> Report[Historial y retención]
    Err --> Report
    Report --> Chat
```

| Ruta | Responsabilidad |
|---|---|
| config/empresas.example.yaml | Plantilla de conexiones y políticas |
| src/agent/company.py | Validación, roles, bloqueo, reloj y credenciales |
| src/agent/sat.py y src/sat | Autenticación, consulta, paginación y descarga XML |
| src/agent/fel.py | Análisis estructural y cálculos Decimal |
| src/agent/matching.py | Catálogo, coincidencias y Claude |
| src/agent/odoo.py | Prevalidación, borradores y adjuntos |
| src/agent/store.py | Definición SQL, auditoría y metadatos |
| src/agent/engine.py | Ciclo de ejecución, recuperación y retención |
| src/agent/chat.py y src/gui/agente.html | Instrucciones y respuestas respaldadas por datos |
| src/agent/__main__.py y tools/*agente.ps1 | Comandos, instalación y programación |
| tests/test_agent*.py | Integración sintética y navegador local |

Cada empresa usa FEL_DATA/empresa_CODIGO/agent.db y temp/AAAA-MM-DD/id/{pendientes,procesados,errores} dentro de su directorio. FEL_DATA se toma del entorno y por defecto apunta a var en el proyecto. En este equipo el proyecto está en OneDrive. **Definir FEL_DATA en una ruta absoluta privada fuera de carpetas sincronizadas antes de trabajar con datos reales.** Usar la misma cuenta y ruta en el panel y la tarea. Una instancia de servicio por almacén. No ejecutar réplicas con bases locales distintas.

La tabla meta fija la identidad empresarial y las fechas first, last y event. runs conserva inicio, evento, estado y reporte JSON. invoices guarda documento y líneas JSON, estado, ruta, ID remoto y reserva de creación. Son únicos UUID, SHA-256 y la combinación de emisor, serie y número por base. review usa UUID y número de línea, aliases usa emisor y descripción normalizada, audit registra hora UTC, rol, acción y referencia. Los informes usan hora de Guatemala. La auditoría identifica el rol, no al individuo. Proteger bases, XML y copias con permisos de Windows y cifrado de disco. Hacer respaldo consistente de cada SQLite y XML antes de cambios, con el servicio detenido. El respaldo del sistema anterior no incluye estas bases.

## Instalación y configuración de pruebas

1. Trabajar en una copia privada con Python instalado. Ejecutar desde la raíz en PowerShell.

```powershell
.\tools\instalar_agente.ps1
Copy-Item -LiteralPath config\empresas.example.yaml -Destination config\empresas.yaml
```

2. Editar la copia y usar un bloque por empresa. Reemplazar todos los valores ficticios. Confirmar NIT sin guion, código interno en mayúsculas, URL HTTPS sin barra final, base técnica e ID de la compañía. Los tres interruptores enabled, upload y sat_authorized comienzan apagados. La existencia de empresas.yaml bloquea las rutas anteriores para impedir acceso global. Reiniciar el panel al cambiar de modalidad. Cambiar el código de una empresa crea otro almacén y requiere migración controlada.

3. Registrar secretos desde la cuenta Windows que ejecutará la tarea. El comando solicita cada valor oculto y usa el almacén de credenciales de Windows. Para cada rol crear un valor aleatorio independiente de 32 a 128 caracteres con un gestor de contraseñas usando letras, números, guion y guion bajo. Conceder solo el rol necesario y rotar al revocar un acceso. El usuario con control de esa cuenta de Windows tiene acceso administrativo a sus secretos.

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m src.agent secret EMPRESA SAT_PASSWORD
& $py -m src.agent secret EMPRESA ODOO_USER
& $py -m src.agent secret EMPRESA ODOO_KEY
& $py -m src.agent secret EMPRESA READER
& $py -m src.agent secret EMPRESA OPERATOR
& $py -m src.agent secret EMPRESA REVIEWER
& $py -m src.agent check EMPRESA
```

El comando check solo consulta versión, autenticación, NIT, campos, permisos y catálogo. Usar una cuenta de integración con lectura de la empresa, proveedores, catálogo, impuestos, monedas, líneas, movimientos y adjuntos. Conceder creación solo de borradores de proveedor y adjuntos en esa empresa. Revisar reglas y automatizaciones de servidor para evitar publicación automática. No conceder pagos, contabilización ni eliminación. Si el plan impide la API, gestionar acceso oficial con Odoo. No sustituirlo con automatización de pantalla no autorizada.

Las variables de entorno del servicio en .env.example tienen prioridad sobre el almacén. El comando del agente no depende de cargar archivos .env. Evitar secretos en archivos, chat, argumentos o logs.

4. Calibrar con personal autorizado los selectores next_selector para el botón siguiente visible y deshabilitado en la última página, empty_selector para una consulta confirmada sin filas y logout_selector para cerrar sesión. El descargador requiere un botón XML individual y UUID visible. Si la estructura cambia o una página es incierta, el evento no avanza. Cada ejecución usa un contexto nuevo sin guardar cookies. Sin selector de salida se cierra el contexto local, sin confirmación de cierre remoto. Activar sat_authorized solo tras verificar permiso y flujo. No hay evasión de CAPTCHA ni MFA. Un agente sin ventana puede necesitar una nueva autorización en cada ejecución.

5. Mapear units por unidad literal del XML y taxes por NombreCorto con los ID confirmados en la compañía de prueba. Solo se envían FACT de proveedor compatibles con el precio y descuento verificados y con IVA incluido o sin impuestos declarados. Otros tipos, impuestos o montos incompatibles se conservan para revisión. No se verifica firma criptográfica, vigencia o anulación ante SAT ni se aplica un XSD completo. No se crean proveedores desconocidos. Si falta uno, verificar su NIT y registrarlo en Odoo antes del reintento.

6. Si se autoriza el envío de descripciones a Anthropic, configurar model con un identificador habilitado y ejecutar el comando secret para CLAUDE. Sin modelo no se hacen solicitudes de IA. La [API Messages](https://platform.claude.com/docs/en/api/messages/create) recibe la descripción y nombres y categorías de hasta ocho candidatos. No recibe el XML, credenciales de SAT/Odoo ni herramientas. Verificar antes que las descripciones no incluyan datos sensibles. La respuesta se restringe a un índice y nivel de confianza. El agente exige además evidencia textual. Sin evidencia suficiente se registra una sugerencia para revisar. No se ajustan importes mediante IA.

### Gemini como alternativa a Claude

Ejecutar ` .\.venv\Scripts\python.exe -m src.agent.setup_gemini ` con la cuenta del servicio. Usar el código de empresa definitivo y pegar la clave en el campo oculto. Consultar modelos y elegir uno compatible con respuestas JSON. La prueba consume cuota y usa datos sintéticos. Tras la verificación, copiar el nombre del modelo en el campo model de esa empresa. Un nombre que comienza con gemini- selecciona Google y utiliza la clave GEMINI de la empresa. Un valor vacío desactiva la IA. El modelo solo interviene en la clasificación de productos. No habilitarlo con información empresarial sin revisar los términos aplicables y autorizar el envío de descripciones, nombres y categorías a Google.

## Uso diario

```powershell
& $py main.py --gui
```

Abrir Agente FEL en el panel local e ingresar código y acceso en los campos correspondientes. El panel se limita a loopback HTTP. No exponer el puerto a la red. Para acceso remoto se requiere una capa autenticada con HTTPS y adaptar el control de origen. El chat interpreta comandos definidos en español sin requerir un modelo generativo.

| Instrucción | Resultado |
|---|---|
| Próxima ejecución | Calendario y estado de habilitación |
| Historial o Reporte de corte | Últimos 20 informes correspondientes |
| ¿Cuántas facturas se procesaron este mes? | Conteo local por fecha de confirmación |
| Muéstrame las facturas que se subieron a Odoo | Últimas 100 confirmadas |
| ¿Cuántas facturas en borrador? | Conteo actual de borradores de proveedor en Odoo para la compañía |
| Facturas en borrador | Hasta 100 borradores de proveedor más recientes de Odoo, incluidos los creados fuera del agente |
| Facturas en revisión | Hasta 100 documentos locales en revisión |
| Productos no encontrados | Hasta 100 líneas pendientes con importes y proveedor |
| Descarga las facturas de esta semana | Descarga y valida de lunes a hoy |
| Descarga del 01/12/2026 al 07/12/2026 | Descarga un intervalo inclusivo |
| Procesa las facturas pendientes | Procesa archivos pendientes de la empresa activa |
| Reprocesa las facturas con errores | Reintenta pendientes y errores |
| Sincroniza del 01/12/2026 al 07/12/2026 | Descarga y procesa, incluye pendientes y errores de la empresa |
| Reanuda ejecución | Repite el evento pendiente en navegador visible para completar MFA |
| Asigna UUID LINEA ID | Guarda equivalencia local por proveedor y descripción para usos posteriores |

Todos los roles pueden consultar. OPERATOR ejecuta y REVIEWER asigna. Usar el UUID completo, número de línea desde 1 e ID de variante product.product. La categoría Productos no encontrados es una cola local. La línea se intenta enviar sin producto preservando el texto original. Si Odoo exige producto o cuenta, corregir configuración y revisar antes de reintentar. No se crean productos, categorías ni movimientos de inventario. La asignación local no escribe sobre facturas existentes. Actualizar manualmente la línea en el borrador si corresponde.

## Programación y producción

Con upload desactivado, procesar requiere leer el catálogo, guarda el resultado local y no crea facturas. Probar primero con una base de prueba, activar upload únicamente allí, comparar por línea cantidades, precios, descuentos, IVA, moneda, proveedor, XML y estado de borrador. Repetir el intervalo para confirmar idempotencia. Probar una interrupción y una consulta vacía. No activar producción hasta comprobar permisos, datos y tratamiento de errores con contabilidad.

El día semanal usa lunes 0 hasta domingo 6. El día de corte se puede configurar de 1 a 28. Cuando coinciden se usa la hora del corte. Se consulta hasta la fecha del evento inclusive a las 02:00 de America/Guatemala. Si start está vacío se comienza el lunes de la semana anterior al primer evento. Después se revisan 35 días previos a la última fecha exitosa, ajustables con overlap. Los períodos largos se dividen en bloques de 60 días. Al reiniciar se consolida el atraso en el evento vencido más reciente. No se generan informes ficticios de eventos omitidos. Las consultas manuales no adelantan el calendario salvo Reanuda ejecución.

Configurar enabled por empresa después de validar. Retirar cualquier tarea anterior que opere las mismas empresas. Ejecutar el instalador del programador con la cuenta de Windows destinada al servicio. La cuenta debe tener permiso de inicio como tarea por lotes y acceso al proyecto y al almacén local.

```powershell
.\tools\programar_agente.ps1 -Cuenta (Read-Host "Cuenta Windows del servicio")
Get-ScheduledTaskInfo -TaskName FEL-Agente
# Para pausar si fuera necesario, ejecutar Disable-ScheduledTask -TaskName FEL-Agente
```

El último comando es únicamente para pausar. La tarea persistente llama a python -m src.agent tick cada 15 minutos, sin depender del chat. Solo trabaja si vence un evento. No se registró la tarea en este equipo durante el desarrollo. Para que se ejecute hace falta que Windows esté encendido. Los errores automáticos tienen hasta tres intentos por evento, separados por al menos 15 minutos. Un rechazo de autorización queda pendiente de intervención. Consultar Historial para identificar la fase o UUID afectado.

Ante una creación incierta, el agente conserva la reserva e intenta localizar el movimiento en Odoo. Si no aparece, se bloquea otra creación automática. Conciliar la reserva con un administrador antes de cualquier recuperación manual. Un importe distinto puede dejar un borrador sin verificar. No se publica ni elimina. Los XML de borradores verificados se limpian al superar retention días desde la carpeta de ejecución. Los archivos con errores se conservan hasta su resolución. Revisar espacio y permisos. Los bloqueos son locales y no impiden carreras con otros integradores externos. Para garantía entre servidores se requiere una restricción de unicidad transaccional en el destino.

## Pruebas y límites comprobados

Ejecutar python -m pytest -q dentro del entorno virtual y revisar que Chromium no figure omitido. La suite cubre el panel HTTP real con Chromium, XML sintético, permisos, clasificación, Odoo simulado, deduplicación, calendario, persistencia, errores de conexión y recuperación. No se realizó una transacción real SAT–Odoo, una prueba contra Claude ni una ejecución del Programador de Windows con una cuenta de servicio. Verificar estos puntos en pruebas antes de producción.
