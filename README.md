# STP Payment Service

Este servicio permite registrar órdenes de pago en el ambiente de pruebas de STP.

## Requisitos

- Python 3.7+
- Dependencias listadas en `requirements.txt`

## Instalación

Cada entorno conserva su propio `config.py` fuera de Git. **Si actualizas una instalación donde Git todavía controla ese archivo, haz una copia privada fuera del repositorio antes del primer pull.** La actualización que deja de rastrearlo puede eliminarlo del directorio de trabajo. Restáuralo desde tu copia antes de iniciar el servicio y verifica las cuatro URL HTTPS de Pagos.

1. Instala las dependencias:
   ```bash
   pip install -r requirements.txt
   ```
2. Solo en una instalación nueva, crea el archivo local a partir de la plantilla.
   ```bash
   test -e config.py || (umask 077 && cp config.example.py config.py)
   ```
3. Sustituye los dominios de ejemplo y completa los datos de la empresa, la cuenta y las instituciones. La plantilla lee la ruta y contraseña de la llave de las variables `STP_CERT_PATH` y `STP_CERT_PASSWORD`. Guarda los secretos fuera de Git y configura los [tokens de órdenes y webhooks](#tokens-de-salida-para-la-api-de-pagos).

## Uso

### Como Script Independiente

Puedes ejecutar `stp_client.py` directamente para realizar la petición con los datos de prueba:
```bash
python stp_client.py
```

### Como Servicio Web (FastAPI)

1. Inicia el servidor:
   ```bash
   python main.py
   ```
   O usando uvicorn con recarga automática:
   ```bash
   python -m uvicorn main:app --reload
   ```

2. Realiza una petición POST al endpoint `/registrar-pago`:
   ```bash
   curl -X POST http://localhost:8000/registrar-pago \
   -H "Content-Type: application/json" \
   -d '{
     "claveRastreo": "123456789",
     "conceptoPago": "Prueba REST",
     "cuentaOrdenante": "646180123412345678",
     "cuentaBeneficiario": "646180110400000007",
     "cuentaParticipanteIndirecto": "646180123412345678",
     "empresa": "EMPRESAPRUEBA",
     "institucionContraparte": "90646",
     "institucionOperante": "90646",
     "monto": "20.00",
     "nombreBeneficiario": "Nombre Beneficiario",
     "nombreOrdenante": "Nombre Ordenante",
     "referenciaNumerica": "123456",
     "rfcCurpBeneficiario": "ND",
     "rfcCurpOrdenante": "ND",
     "tipoCuentaBeneficiario": "40",
     "tipoCuentaOrdenante": "40",
     "tipoPago": "1",
     "latitud": "19.370312",
     "longitud": "-99.180617",
     "firma": "VUtSTfmBf7LdnXtPgz+SiRH7yn1ZXrtexGpdcTj/oRREiQcTSo0UUam01sFMNC6HgqQovUlDIoilM/zd6cGjzsI8VmpXG/d9M0fk8OljGBcuS1rzK0RoCpmi7jRm2YkpEEKgKmwGIqQlDoJQqU1izLqNYt3NYMR6A7icuyoefEP1YqggSQ0+5pEWDoO/mSlAbCi3fDzdVrDrRr48rrBW08D3dDBSF2kMZqtYhK2OxWhgziVigZuy0kZpg0yt3j1bLFhOLKbp6ieReIHI5/B7OZPQ24aWzcxiRdN3OAfWzfN3f3DM8becDoTEbR6GnFsDCf8ohsOJ0HaV2ZhmTORG1w=="
   }'
   ```

### Acceso a crear-orden-stp

Solo `POST /crear-orden-stp` exige el encabezado `Authorization: Bearer <token>`. Python valida la solicitud con el mismo `PAGO_BEARER_TOKEN` que usa para llamar a `CrearOrdenSTPDB` y `ActualizarOrdenSTPDB`. Esa credencial no se envía a STP. Los webhooks siguen usando `WEBHOOK_BEARER_TOKEN` para sus envíos a Pagos.

1. Si ya tienes `PAGO_BEARER_TOKEN` o `~/.config/stp-services/pago.token` configurado para Uvicorn, reutiliza ese valor. La variable tiene prioridad sobre el archivo, incluso si está vacía. Al cambiar el token, actualiza también los clientes que crean órdenes.
2. Configura los clientes y reinicia Uvicorn tras el despliegue o al cambiar el archivo. En Postman selecciona **Authorization → Bearer Token** y pega solo el valor. Para el acceso remoto usa HTTPS o un túnel SSH. No envíes el secreto por HTTP a la IP pública.
3. Para probar sin crear una orden, envía un objeto vacío `{}` desde la instancia. **La primera prueba genera un intento de auditoría** y devuelve `401`. Con el token válido se espera `422` porque faltan los campos obligatorios. Si presentas un Bearer y falta la configuración de acceso del servidor o es inválida, se devuelve `503`.

```bash
url=http://127.0.0.1:8000/crear-orden-stp
curl -i -H 'Content-Type: application/json' -d '{}' "$url"
printf 'Authorization: Bearer %s\n' "${PAGO_BEARER_TOKEN-$(< "$HOME/.config/stp-services/pago.token")}" |
    curl -i -H @- -H 'Content-Type: application/json' -d '{}' "$url"
```

### Auditoría de intentos rechazados

Antes de responder `401` en `POST /crear-orden-stp`, el servicio intenta un único POST HTTPS a `/api/Pago/RegistrarIntentoSTP`. Usa el `PAGO_BEARER_TOKEN` configurado en el servidor. El encabezado recibido del cliente se descarta. La solicitud rechazada no crea una orden, no llama a STP y no actualiza Pagos.

| Solicitud | `motivo` |
| --- | --- |
| Sin encabezado `Authorization` o con el encabezado vacío | `SIN_BEARER` |
| Credencial incorrecta, formato inválido o encabezado duplicado | `BEARER_INVALIDO` |

El JSON de auditoría incluye `nombreBeneficiario`, `cuentaBeneficiario`, `tipoCuentaBeneficiario`, `institucionContraparte`, `monto`, `conceptoPago`, `id_sucursal` e `id_bloque`. Si faltan tipo de cuenta, institución, monto o concepto, se usan los valores configurados para las órdenes. Los demás campos ausentes se envían como texto vacío o cero. El origen de `ip_origen` es el cliente que identifica Uvicorn y `user_agent` viene del encabezado HTTP. El servicio determina el `motivo`. Estos datos describen un intento y no acreditan un pago.

Si el `config.py` local aún no incluye `REGISTRAR_INTENTO_STP_URL`, se usa el mismo esquema, servidor y puerto de `CREAR_ORDEN_STP_DB_URL` con la ruta `/api/Pago/RegistrarIntentoSTP`. Con el servidor de Europiel, la URL es `https://app.europiel.com.mx/api/Pago/RegistrarIntentoSTP`.

La llamada de auditoría tiene un tiempo de espera de 3 segundos por conexión y lectura, sin redirecciones ni reintentos. Si falla, se mantiene el `401` y Uvicorn registra una advertencia. Para revisar el resultado HTTP sin imprimir credenciales ni datos bancarios, ejecuta `grep -aF 'RegistrarIntentoSTP' uvicorn.log | tail -20`. Un resultado HTTP exitoso por sí solo no confirma la inserción en la base de datos.

### Tokens de salida para la API de Pagos

Python agrega `Authorization: Bearer <token>` a las peticiones HTTPS a Pagos. Los webhooks utilizan una credencial independiente de la de órdenes y auditoría. Ninguna se envía a STP.

| Destinos | Archivo del usuario que ejecuta Uvicorn | Variable de entorno opcional |
| --- | --- | --- |
| `CrearOrdenSTPDB`, `ActualizarOrdenSTPDB`, `RegistrarIntentoSTP` | `~/.config/stp-services/pago.token` | `PAGO_BEARER_TOKEN` |
| `WebhookSTP`, `WebhookCEP` | `~/.config/stp-services/webhook.token` | `WEBHOOK_BEARER_TOKEN` |

Al arrancar, el servicio usa la variable de entorno si está definida. Si está ausente, lee el archivo correspondiente. Cada archivo contiene solo el valor del token en una línea, sin comillas ni el prefijo `Bearer`. No se cargan archivos `.env`. Si cambias un archivo, reinicia Uvicorn y comprueba que una variable de entorno anterior no esté sustituyendo el valor nuevo.

### Guardar un token en Ubuntu

Si ya tienes los tokens configurados, omite este paso. Para guardar el token de órdenes, ejecuta este bloque en Bash como el usuario de Uvicorn. Para guardar el de webhooks, cambia el nombre del archivo a `webhook.token`. El bloque reemplaza solo el archivo seleccionado.

```bash
(
    set -e
    umask 077
    carpeta="$HOME/.config/stp-services"
    archivo="$carpeta/pago.token"
    mkdir -p "$carpeta"
    chmod 700 "$carpeta"
    read -rsp 'Token sin prefijo Bearer: ' valor
    printf '\n'
    if [[ -z "$valor" || "$valor" == *[[:space:]]* ]]; then
        echo 'El token está vacío o contiene espacios. No se guardó.'
        exit 1
    fi
    printf '%s\n' "$valor" > "$archivo"
    chmod 600 "$archivo"
)
```

Antes de desplegar, comprueba que las URL de Pagos acepten HTTPS con certificados válidos. Conserva la configuración de STP propia del servidor. Una credencial ausente o inválida impide el envío de las solicitudes que la requieren. Los destinos de creación y actualización se validan juntos antes de iniciar la orden.

### Creación y actualización de órdenes

`POST /crear-orden-stp` llama a los servicios configurados en `config.py` en este orden.

1. Envía a `CrearOrdenSTPDB` un POST JSON con los 16 campos de la orden que recibía el procedimiento SQL. Espera un objeto JSON con la clave de rastreo, por ejemplo `{"claveRastreo":"RASTREO-123"}`. También admite `clave_rastreo`. Si falta la clave, la ruta devuelve un error antes de registrar el pago en STP.
2. Usa esa clave para firmar la orden y registrarla en STP.
3. Al recibir el ID de STP, envía a `ActualizarOrdenSTPDB` un POST JSON con `clave_rastreo` e `id_orden_stp`. Si la actualización falla, la ruta registra el error con ambos identificadores y devuelve al cliente la orden que STP ya registró.

La implementación SQL anterior está en [el respaldo de órdenes y CEP](respaldos/crear_orden_y_cep_sql.py.bak).

### Consultar las llamadas a los webhooks

Al recibir la primera notificación, FastAPI crea `logs/` junto a `main.py`. Escribe una línea JSON por evento, con la hora local del servidor y su desfase UTC. La cuenta que ejecuta el servicio necesita permiso de escritura en esa carpeta. Si falla la escritura, el evento se envía al registro de advertencias del proceso.

| Archivo diario | Contenido |
| --- | --- |
| `webhook_cep_YYYY-MM-DD.log` | Recepción, intento de envío a `WebhookCEP` y resultado |
| `webhook_stp_YYYY-MM-DD.log` | Llamadas a `POST /webhook` y resultado del envío a `webhookstp` |
| `errores_YYYY-MM-DD.log` | Copia de los resultados con errores de ambos webhooks |

Desde la carpeta del proyecto en PowerShell, después de la primera llamada de CEP del día, puedes seguir el archivo en vivo.

```powershell
$hoy = Get-Date -Format 'yyyy-MM-dd'
Get-Content ".\logs\webhook_cep_$hoy.log" -Tail 20 -Wait
```

Para confirmar que Python llegó al punto de enviar el CEP, busca `envio_cep` en el archivo o en la consola de Uvicorn con nivel `INFO`. Los tres eventos comparten el mismo `id_solicitud`.

1. `recepcion` indica que FastAPI validó el cuerpo de la solicitud.
2. `envio_cep` se escribe justo antes de ejecutar `requests.post`, con la clave de rastreo, el método y el destino configurado en `WEBHOOK_CEP_URL`. Se omiten las credenciales, los parámetros de consulta y el fragmento. El intento queda registrado aunque falle la conexión.
3. `resultado` indica si se recibió respuesta de la API de pagos. Para comprobar la llegada a IIS, compara la hora de `envio_cep` con el registro del servidor teniendo en cuenta el desfase UTC.

Para consultar los resultados de una clave de rastreo en ambos webhooks, reemplaza el valor de `$clave`.

```powershell
$clave = 'RASTREO-123'
Get-Content .\logs\webhook_*.log | ForEach-Object { $_ | ConvertFrom-Json } |
    Where-Object { $_.clave_rastreo -eq $clave -and $_.evento -eq 'resultado' } |
    Select-Object fecha, ruta, http_local, http_pagos, duracion_ms, exito, filas, error
```

Para `/webhook` de liquidación se registran `recepcion` y `resultado`. Se registra la IP que ve FastAPI, que puede ser la del proxy. La bitácora omite los cuerpos completos, la CLABE, el RFC, el nombre, la URL del comprobante y el sello. Limita el acceso a los archivos porque contienen IP y claves de rastreo.

| Señal | Interpretación |
| --- | --- |
| `http_local=422`, `http_pagos=null` | FastAPI rechazó la solicitud antes del reenvío. Solo se genera el resultado con `campos_invalidos`. |
| `http_local=502` | `http_pagos` conserva el código original de la API o vale `null` si falló la conexión. |
| `http_local=503`, `error=configuracion` | Comprueba el token de los webhooks y la URL HTTPS de destino. Se detuvo el reenvío antes de contactar a Pagos. |
| `http_local=504` | Se agotó la espera de la API de pagos. |
| `http_local=200` | La API respondió 2xx. Para respuestas JSON de hasta 64 KiB se anotan `exito` y `filas` o `filasAfectadas` si vienen en el primer nivel. Un error declarado o cero filas también queda en el archivo de errores. |

Un acuse HTTP 200 por sí solo no confirma la escritura en SQL. Las llamadas directas a la API de pagos que omiten FastAPI se consultan en los registros de IIS.

### Webhook de Liquidación

El endpoint `POST /webhook` recibe notificaciones de STP y envía un POST JSON a `https://app.europiel.com.mx/api/Pago/WebhookSTP`. Envía los campos `claveRastreo`, `id`, `estado`, `causaDevolucion` y `tsLiquidacion`. Si STP omite `causaDevolucion`, el servicio recibe `null`. El código de guardado anterior está en [el respaldo SQL del webhook](respaldos/webhook_sql.py.bak).

El siguiente ejemplo llama a la aplicación local, que reenviará la notificación al servicio de pagos configurado en `config.WEBHOOK_STP_URL`.
```bash
curl -X POST http://localhost:8000/webhook \
-H "Content-Type: application/json" \
-d "{
 \"id\": 12342912,
 \"empresa\": \"string\",
 \"claveRastreo\": \"string\",
 \"estado\": \"LQ\",
 \"causaDevolucion\": \"string\",
 \"tsLiquidacion\": \"1634919027297\"
}"
```

El webhook responde con el siguiente JSON cuando el servicio de pagos devuelve HTTP 2xx. Si se agota el tiempo de espera, responde con 504. Ante otros errores de comunicación o respuestas fuera de 2xx, responde con 502.

```json
{"mensaje":"recibido"}
```

### Webhook de CEP (Comprobante Electrónico de Pago)

El endpoint `POST /webhook-cep` reenvía los ocho campos del comprobante mediante un POST JSON a `WebhookCEP`. Confirma la recepción cuando el servicio responde con HTTP 2xx. Ante una espera agotada devuelve 504 y ante otros fallos de comunicación o respuestas fuera de 2xx devuelve 502.

El siguiente ejemplo llama a la aplicación local y esta reenvía el comprobante al destino configurado en `config.WEBHOOK_CEP_URL`.
```bash
curl -X POST http://localhost:8000/webhook-cep \
-H "Content-Type: application/json" \
-d '{
    "rfcCep": "MAAN8609106DA",
    "urlCEP": "http://example.com/cep",
    "nombreCep": "NICOLAS MARIN ALVARADO",
    "empresa": "VALIDADORA",
    "fechaOperacion": "19691231",
    "sello": "aiBme48xn84xspLEQ0WE",
    "claveRastreo": "STPCRPT1661795995902IDZOLNV",
    "cuentaBeneficiario": "152580100000000307"
}'
```

Respuesta esperada:
```json
{"mensaje":"recibido"}
```
