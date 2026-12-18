# Agente FEL en Linux con Docker Compose

## Importar archivos sin consultar la SAT

En **Importar facturas XML o ZIP**, selecciona hasta 100 XML de compras tipo FACT, sueltos o en ZIP sin contraseña. Pulsa **Analizar y crear borradores**. El envío admite 20 MiB en total, un máximo de 10 millones de bytes por XML y 50 millones de bytes descomprimidos. Si hay un archivo inválido, corrígelo y vuelve a enviar el lote. Usa solo originales de una fuente confiable. La validación estructural y del NIT no certifica la autenticidad de la firma.

Administración y Operación pueden importar. Configura Gemini, Odoo, IVA y unidades previamente. Las descripciones se envían a Gemini. Las facturas sin análisis válido quedan en revisión. La bandeja indica qué borradores fueron verificados en Odoo. El navegador puede cerrarse una vez que el trabajo esté en cola.

Si se usa Nginx delante de la aplicación, permite un cuerpo multipart de 21 MiB para POST /api/upload. Mantén los límites de las demás rutas.

## Recuperar el acceso desde el navegador

Antes de olvidar la contraseña, abre **Contraseña y recuperación de mi cuenta**, escribe tu contraseña actual y pulsa **Generar clave de recuperación**. Guarda la clave en un gestor de contraseñas. Se muestra durante 60 segundos y sirve una vez durante 90 días. Generar otra clave o cambiar tu contraseña invalida la anterior.

En **Olvidé mi contraseña**, indica empresa, usuario, clave de recuperación y contraseña nueva de al menos 12 caracteres. Se cerrarán todas las sesiones de esa cuenta. Vuelve a entrar y genera otra clave. Si no guardaste una clave vigente, solicita a otro administrador de tu empresa que restablezca tu acceso.

## Qué se instala

Caddy recibe las conexiones HTTPS en el dominio elegido. Waitress sirve el portal Python y los permisos de cada empresa. Un proceso independiente revisa el calendario cada 25 segundos, ejecuta Playwright sin escritorio y consume una cola de trabajos SQLite. La página puede cerrarse. Se mantiene un trabajo activo por empresa y hasta tres empresas en paralelo. Usa una sola instancia de cada servicio y un solo host con disco persistente local.

El ZIP de servidor contiene el código necesario para Linux. No incluye datos de la instalación Windows, claves, catálogos ni informes. Para migrar, conserva los originales y revisa los UUID ya presentes en Odoo antes de habilitar la primera ejecución. No mantengas el programador anterior operando la misma empresa.

## Instalación inicial por el administrador del servidor

1. Usa Linux con Docker Engine, el complemento Compose v2 con soporte para --wait, OpenSSL y unzip. Asegura que Docker arranque al iniciar el servidor. Los comandos siguientes suponen Docker con privilegios estándar de sistema, sin reasignación de UID. El despliegue no está configurado para Docker rootless.
2. Apunta un nombre DNS al servidor. Configura TCP 80 y 443 hacia Caddy. Restringe el acceso al portal a la red corporativa o VPN según la política de la empresa y garantiza que Caddy pueda obtener el certificado. No expongas el puerto 8080 ni las bases SQLite. Permite conexiones salientes HTTPS a SAT, al dominio autorizado de Odoo y a Google si activas Gemini.
3. En el directorio de instalación privado descomprime y configura el paquete. Si ya hay una instalación, conserva deploy/server.env y .fel-secrets.

```sh
sudo mkdir -p /opt/fel
sudo unzip -n fel-server.zip -d /opt/fel
cd /opt/fel
sudo cp -n deploy/server.env.example deploy/server.env
sudoedit deploy/server.env
```

Indica FEL_DOMAIN con el dominio del portal, sin protocolo ni barra. Asigna FEL_ODOO_HOSTS al dominio real de Odoo, sin protocolo. Para varias empresas separa los hosts por comas sin espacios. No introduzcas credenciales en ese archivo.

```sh
sudo sh deploy/install.sh
sudo docker compose --env-file deploy/server.env ps
```

El instalador genera .fel-secrets/master y .fel-secrets/bootstrap con permisos para UID 10001. Mantén la clave maestra en una copia cifrada aparte. Sin ella no podrán recuperarse las credenciales tras una restauración. El código bootstrap permite registrar empresas. Consúltalo en privado con el administrador del servidor y no lo envíes por chat. Una vez completadas las altas, puedes desactivar nuevos registros vaciando solo el contenido del archivo bootstrap instalado y manteniendo su montaje. Para nuevas altas, genera un nuevo código aleatorio de 32 bytes o más en ese archivo. El instalador requiere un archivo no vacío al actualizar, por lo que se recomienda rotar y custodiar el código.

## Primer acceso en el navegador

Entra en https:// seguido del dominio configurado. Confirma que el certificado es válido y selecciona **Registrar empresa**.

| Campo | Valor para la instalación actual |
|---|---|
| Empresa | EMPRESA |
| Usuario y contraseña | Nuevo administrador del portal. Usa una contraseña única de al menos 12 caracteres |
| Código de instalación | Contenido privado de .fel-secrets/bootstrap |
| Razón social y NIT | La razón social registrada y el NIT sin guion |
| Dominio y base de Odoo | Dominio autorizado y nombre técnico confirmado de la base |

Utiliza el código de empresa y tus credenciales del portal en cada inicio de sesión. Las sesiones vencen a las ocho horas. Salir revoca la sesión activa. El alta de empresa vincula el NIT, el dominio y la base. No reutilices códigos para compañías distintas.

## Configurar todo desde la web

- **Conexiones.** Guarda la contraseña de Agencia Virtual. Se verifica al ejecutar la primera consulta. Ingresa la clave y el nombre de un modelo Gemini disponible, por ejemplo gemini-3.1-flash-lite. Deja el modelo vacío y guarda para desactivar la IA. Autoriza primero el tratamiento de descripciones y nombres de catálogo por Google. Los importes proceden del XML.
- **Odoo.** Usa el dominio y el nombre de la base de tu instancia de Odoo. Odoo 20 utiliza la [API JSON-2](https://www.odoo.com/documentation/20.0/developer/reference/external_api.html) con clave de API y el correo vacío. Para Odoo 19 se conserva XML-RPC con correo y clave. El servidor comprueba la versión, el NIT y la lectura del catálogo antes de guardar la clave. El plan de Odoo debe permitir API externa. Renueva la clave antes de su vencimiento. Los permisos de creación se comprueban al habilitar borradores. Prueba en una empresa y una base de pruebas antes de operar con datos reales.
- **Administración.** Crea cuentas personales de consulta, operación o revisión. Actualizar el usuario reemplaza su contraseña y rol e invalida sus sesiones. Retirar acceso también cierra las sesiones. El administrador gestiona las conexiones y el calendario. El operador descarga y crea borradores. El revisor puede guardar una equivalencia desde el chat con «Asigna UUID LINEA ID».
- **Descarga y análisis.** Elige el período y pulsa Descargar y analizar. La bandeja muestra los archivos disponibles, las líneas originales y el análisis. Ver permite revisar antes de crear el borrador individual. Conservar el texto original no requiere que la descripción sea idéntica al nombre de la variante vinculada. Se admiten borradores de proveedor tipo FACT compatibles con las unidades e impuestos configurados. Los PDF sin correspondencia comprobable no se adjuntan. Ante un error consulta Historial antes de repetir.
- **Segundo factor.** Cuando SAT requiera un código, un operador o administrador debe abrir el portal y completar la autorización dentro del plazo de SAT. El desafío es temporal, limitado a esa empresa y de un solo uso. Si expira, usa Reintentar autorización SAT. Un CAPTCHA u otra comprobación no soportada puede requerir gestión directa en SAT. No se intenta eludir estos controles. El calendario no garantiza una descarga desatendida cuando el portal exige presencia humana.
- **Calendario.** Inicialmente apagado. Tras las pruebas, configura la primera fecha, los lunes a las 02:00 y el corte del día 5 a las 02:00, en America/Guatemala. Coincidencias se ejecutan una sola vez. Se revisan 35 días anteriores por defecto. La activación puede recuperar el último evento pendiente. Los reintentos de errores automáticos se limitan a tres intentos por evento. Desactiva el calendario para detener futuros eventos. La pausa de envíos también deshabilita la creación de borradores. Las operaciones que ya comenzaron pueden finalizar.
- **Historial.** Consulta el último trabajo en la cabecera o escribe Historial, Próxima ejecución o Reporte de corte. Ante una reserva de creación sin respuesta, revisa el UUID en Odoo. El agente evita emitir una segunda creación si no puede aclarar el resultado.

## Operación y recuperaciones

```sh
cd /opt/fel
sudo docker compose --env-file deploy/server.env ps
sudo docker compose --env-file deploy/server.env logs --tail 60 web worker
sudo docker compose --env-file deploy/server.env restart worker
```

El último comando es para incidencias del procesador. El estado de servicio se refleja también en el portal. La política unless-stopped reinicia procesos que salen y servicios al reiniciar Docker si no fueron detenidos manualmente. Un contenedor marcado unhealthy no se reinicia por ese solo hecho. Configura supervisión externa del estado de Docker, del HTTPS y del espacio libre. Un único servidor no cubre una avería del host.

El volumen fel_data contiene service.db con la cola, sesiones y secretos cifrados, además de una carpeta empresa_CODIGO con agent.db y los XML y PDF. Los documentos y metadatos fiscales requieren cifrado de disco y copias protegidas. Programa respaldos del volumen y guarda por separado la clave maestra y la configuración de despliegue. Para obtener una copia consistente detén web y worker, realiza una instantánea del volumen y vuelve a iniciarlos. Ensaya la restauración en un host aislado con la misma clave y rutas. Evita iniciar dos procesadores sobre la misma empresa y nunca uses down -v para actualizar.

Para actualizar, conserva los volúmenes, secretos y el archivo de entorno, sustituye el código del paquete y vuelve a ejecutar el instalador. Valida que el proxy responde por HTTPS, que el procesador figura activo y que el historial permanece después de reiniciar. Ensaya un rango corto, comprueba IVA y nombres en un borrador y repite la consulta para verificar duplicados antes de activar producción.
