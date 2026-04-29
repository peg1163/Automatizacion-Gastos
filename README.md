# MVP Local de Gastos por Telegram

Aplicacion local en Python 3.11+ que recibe fotos de comprobantes por Telegram usando long polling, extrae datos con OpenAI, guarda la imagen en disco e inserta el gasto en Supabase.

## Arquitectura

Una sola aplicacion con modulos separados por responsabilidad:

- `app/telegram_handler.py`: long polling, lectura de updates, descarga de archivos y respuestas al usuario.
- `app/orchestrator.py`: flujo principal, interpretacion del texto, deduplicacion y coordinacion.
- `app/openai_parser.py`: envio de imagen + texto a OpenAI con JSON Schema estricto.
- `app/supabase_writer.py`: escritura en Supabase mediante el cliente oficial.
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
7. Se inserta un registro en `public.expenses` en Supabase.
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
│   ├── supabase_writer.py
│   ├── state_store.py
│   └── telegram_handler.py
├── logs
├── state
└── storage
```

## Variables de entorno

Usa `.env` a partir de `.env.example`:

```env
TELEGRAM_BOT_TOKEN=
OPENAI_API_KEY=
SUPABASE_URL=
SUPABASE_KEY=
SUPABASE_USER_ID=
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

## Preparacion de Supabase

1. Crea un proyecto en Supabase.
2. Ejecuta el SQL de creacion de la tabla `public.expenses`.
3. Desde `Project Settings > API`, copia `Project URL` y `service_role key`.
4. Coloca esos valores en `SUPABASE_URL` y `SUPABASE_KEY`.
5. Define `SUPABASE_USER_ID` con un UUID valido de `auth.users.id`.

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
2. Verifica que `.env` tenga `SUPABASE_URL`, `SUPABASE_KEY` y `SUPABASE_USER_ID`.
3. Ejecuta:

```powershell
docker compose up --build
```

La configuracion monta:

- `./storage` para imagenes
- `./logs` para logs JSON
- `./state` para `update_id`, pendientes y deduplicacion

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

## Columnas escritas en Supabase

La app inserta en `public.expenses`:

- `user_id`
- `fecha_consumo`
- `comercio`
- `monto`
- `moneda`
- `tipo_comprobante`
- `numero_comprobante`
- `categoria`
- `confianza_extraccion`
- `requiere_revision`
- `origen`
- `raw_data`

## Duplicados y estado

El MVP evita reprocesar gastos con dos mecanismos simples:

1. `state/telegram_state.json` guarda `last_update_id` para no releer updates viejos.
2. El mismo archivo mantiene un cache de `chat_id:message_id` ya procesados.

Ademas, `raw_data` guarda el JSON completo del gasto junto con metadatos del mensaje de Telegram.

## Logs

Los logs salen por consola y tambien se guardan en `logs/app.log` en formato JSON por linea.

Casos contemplados:

- mensaje sin imagen
- voucher en formato no soportado
- error descargando imagen
- error llamando OpenAI
- JSON invalido de OpenAI
- error insertando en Supabase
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
- `tipo_movimiento`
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

Tipos de movimiento soportados:

- `Consumo`
- `Ingreso`

## Notas operativas

- No usa webhook.
- Usa Supabase como base de datos.
- No usa microservicios.
- Todo corre en una sola app y es facil de migrar despues a un backend cloud.

## Troubleshooting rapido

### El bot no responde

- Verifica que el token sea correcto.
- Asegurate de haber abierto chat con el bot al menos una vez.
- Revisa `logs/app.log`.

### Supabase devuelve error de permisos o `user_id`

- Verifica que `SUPABASE_KEY` permita insertar en `public.expenses`.
- Verifica que `SUPABASE_USER_ID` exista en `auth.users`.

### OpenAI devuelve error

- Verifica `OPENAI_API_KEY`.
- Revisa si el modelo configurado en `OPENAI_MODEL` esta disponible en tu cuenta.
