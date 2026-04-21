# MVP Local de Gastos por Telegram

Aplicacion local en Python 3.11+ que recibe fotos de comprobantes por Telegram usando long polling, extrae datos con OpenAI, guarda la imagen en disco y registra el gasto en Google Sheets para su consumo posterior desde Power BI.

## Arquitectura

Una sola aplicacion con modulos separados por responsabilidad:

- `app/telegram_handler.py`: long polling, lectura de updates, descarga de archivos y respuestas al usuario.
- `app/orchestrator.py`: flujo principal, interpretacion del texto, deduplicacion y coordinacion.
- `app/openai_parser.py`: envio de imagen + texto a OpenAI con JSON Schema estricto.
- `app/sheets_writer.py`: escritura en Google Sheets mediante Service Account.
- `app/file_storage.py`: persistencia local de imagenes.
- `app/config.py`: carga de variables de entorno y configuracion base.
- `main.py`: punto de entrada.

## Flujo funcional

1. El usuario envia una foto del comprobante con caption, o envia la foto y luego un texto.
2. La app recibe el update por long polling.
3. Se detecta el medio de pago y la descripcion a partir del texto.
4. Se descarga la foto, imagen enviada como documento o PDF desde Telegram. Tambien admite registro manual por texto.
5. OpenAI devuelve un JSON estricto con los campos del gasto.
6. Se guarda la imagen en `storage/receipts/YYYY/MM/`.
7. Se agrega una fila en Google Sheets.
8. Se registra tambien la identidad del remitente de Telegram.
9. Se responde al usuario por Telegram.

## Estructura del proyecto

```text
.
├── .env.example
├── .gitignore
├── Dockerfile
├── README.md
├── docker-compose.yml
├── main.py
├── requirements.txt
├── app
│   ├── __init__.py
│   ├── config.py
│   ├── file_storage.py
│   ├── logging_utils.py
│   ├── models.py
│   ├── openai_parser.py
│   ├── orchestrator.py
│   ├── sheets_writer.py
│   ├── state_store.py
│   └── telegram_handler.py
├── credentials
├── logs
├── state
└── storage
```

## Variables de entorno

Usa `.env` a partir de `.env.example`:

```env
TELEGRAM_BOT_TOKEN=
OPENAI_API_KEY=
GOOGLE_APPLICATION_CREDENTIALS=credentials/service-account.json
GOOGLE_SHEETS_SPREADSHEET_ID=
GOOGLE_SHEETS_WORKSHEET_NAME=Gastos
STORAGE_DIR=storage/receipts
LOG_LEVEL=INFO
```

Variable opcional:

```env
OPENAI_MODEL=gpt-5.4-mini
```

## Preparacion de Telegram

### 1. Crear el bot con BotFather

1. Abre Telegram y busca `@BotFather`.
2. Ejecuta `/newbot`.
3. Define un nombre visible para el bot.
4. Define un username terminado en `bot`.
5. Copia el token entregado por BotFather.
6. Pega ese token en `TELEGRAM_BOT_TOKEN`.

### 2. Primer mensaje al bot

Antes de probar el long polling, abre el chat con tu bot y envia cualquier mensaje para que Telegram habilite la conversacion.

## Preparacion de Google Sheets

### 1. Crear proyecto y habilitar API

1. Entra a Google Cloud Console.
2. Crea un proyecto nuevo o reutiliza uno.
3. Habilita la Google Sheets API.

### 2. Crear Service Account

1. Ve a `IAM y administracion` > `Cuentas de servicio`.
2. Crea una nueva cuenta de servicio.
3. Asigna un nombre, por ejemplo `gastos-telegram-mvp`.
4. Entra a la cuenta creada y abre `Claves`.
5. Crea una clave nueva en formato JSON.
6. Descarga el archivo y guardalo en `credentials/service-account.json`.

### 3. Compartir la hoja

1. Crea una hoja de calculo en Google Sheets.
2. Crea una pestaña, por ejemplo `Gastos`.
3. Comparte la hoja con el correo de la Service Account.
4. Copia el ID del spreadsheet desde la URL:

```text
https://docs.google.com/spreadsheets/d/SPREADSHEET_ID/edit#gid=0
```

5. Coloca ese valor en `GOOGLE_SHEETS_SPREADSHEET_ID`.
6. Coloca el nombre de la pestaña en `GOOGLE_SHEETS_WORKSHEET_NAME`.

## Ejecucion local

### 1. Crear entorno virtual

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Crear archivo `.env`

```powershell
Copy-Item .env.example .env
```

Edita `.env` y completa los valores reales.

### 3. Ejecutar la app

```powershell
python main.py
```

La app empezara a hacer long polling inmediatamente.

## Ejecucion con Docker Compose

1. Completa tu `.env`.
2. Coloca el JSON de credenciales en `credentials/service-account.json`.
3. Ejecuta:

```powershell
docker compose up --build
```

La configuracion monta:

- `./storage` para imagenes
- `./logs` para logs JSON
- `./state` para `update_id`, pendientes y deduplicacion
- `./credentials` para la Service Account

## Formato esperado del mensaje

Ejemplos validos:

- `yape almuerzo`
- `visa bcp taxi`
- `efectivo utiles`
- `yape almuerzo 24.50`
- `bbva farmacia 87.30`

Tambien soporta:

1. Foto con caption.
2. Foto sin caption seguida por un mensaje de texto corto.
3. Voucher enviado como documento de imagen o PDF.
4. Registro manual solo por texto, idealmente incluyendo monto.

## Reglas de interpretacion del texto

- `yape` -> `Yape`
- `plin` -> `Plin`
- `efectivo` -> `Efectivo`
- `bcp` + `visa` o `tarjeta` -> `Tarjeta BCP`
- `bbva` -> `Tarjeta BBVA`
- `interbank` -> `Tarjeta Interbank`
- si no se detecta -> `No identificado`

La descripcion del usuario se obtiene quitando los tokens del medio de pago y dejando el resto del texto.

## Columnas escritas en Google Sheets

- `id_registro`
- `fecha_registro`
- `fecha_consumo`
- `comercio`
- `monto`
- `moneda`
- `categoria`
- `medio_pago`
- `descripcion_usuario`
- `tipo_comprobante`
- `numero_comprobante`
- `confianza_extraccion`
- `requiere_revision`
- `image_path`
- `telegram_message_id`
- `telegram_user_id`
- `telegram_username`
- `telegram_full_name`

La primera vez la app crea los encabezados si la pestaña esta vacia.

## Duplicados y estado

El MVP evita reprocesar gastos con dos mecanismos simples:

1. `state/telegram_state.json` guarda `last_update_id` para no releer updates viejos.
2. El mismo archivo mantiene un cache de `chat_id:message_id` ya procesados.

Ademas, `id_registro` se genera de manera deterministica a partir de `chat_id` y `message_id`, lo que ayuda a rastrear reintentos.

## Logs

Los logs salen por consola y tambien se guardan en `logs/app.log` en formato JSON por linea.

Casos contemplados:

- mensaje sin imagen
- voucher en formato no soportado
- error descargando imagen
- error llamando OpenAI
- JSON invalido de OpenAI
- error escribiendo a Google Sheets
- duplicado ya procesado

## Regla de confianza

- Si `confianza_extraccion` es menor a `0.50`, el gasto no se registra.
- El bot responde pidiendo una foto mas clara o que se envie el monto manualmente por texto.
- El umbral se puede cambiar con `EXTRACTION_MIN_CONFIDENCE`.

## Campos que devuelve OpenAI

El parser fuerza un JSON estricto con estos campos:

- `fecha_consumo`
- `comercio`
- `monto`
- `moneda`
- `tipo_comprobante`
- `numero_comprobante`
- `categoria`
- `confianza_extraccion`
- `requiere_revision`

Categorias soportadas:

- `Alimentacion`
- `Transporte`
- `Salud`
- `Hogar`
- `Compras`
- `Educacion`
- `Servicios`
- `Trabajo`
- `Entretenimiento`
- `Otros`

## Notas operativas

- No usa webhook.
- No usa base de datos.
- No usa microservicios.
- Todo corre en una sola app y es facil de migrar despues a un backend cloud.

## Troubleshooting rapido

### El bot no responde

- Verifica que el token sea correcto.
- Asegurate de haber abierto chat con el bot al menos una vez.
- Revisa `logs/app.log`.

### Google Sheets devuelve error de permisos

- Verifica que la Service Account tenga la hoja compartida.
- Verifica que `GOOGLE_APPLICATION_CREDENTIALS` apunte al JSON correcto.

### OpenAI devuelve error

- Verifica `OPENAI_API_KEY`.
- Revisa si el modelo configurado en `OPENAI_MODEL` esta disponible en tu cuenta.
