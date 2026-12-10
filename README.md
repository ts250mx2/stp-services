# STP Payment Service

Este servicio permite registrar órdenes de pago en el ambiente de pruebas de STP.

## Requisitos

- Python 3.7+
- Dependencias listadas en `requirements.txt`

## Instalación

1. Instala las dependencias:
   ```bash
   pip install -r requirements.txt
   ```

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

### Creación y actualización de órdenes

`POST /crear-orden-stp` llama a los servicios configurados en `config.py` en este orden.

1. Envía a `CrearOrdenSTPDB` un POST JSON con los 16 campos de la orden que recibía el procedimiento SQL. Espera un objeto JSON con la clave de rastreo, por ejemplo `{"claveRastreo":"RASTREO-123"}`. También admite `clave_rastreo`. Si falta la clave, la ruta devuelve un error antes de registrar el pago en STP.
2. Usa esa clave para firmar la orden y registrarla en STP.
3. Al recibir el ID de STP, envía a `ActualizarOrdenSTPDB` un POST JSON con `clave_rastreo` e `id_orden_stp`. Si la actualización falla, la ruta registra el error con ambos identificadores y devuelve al cliente la orden que STP ya registró.

La implementación SQL anterior está en [el respaldo de órdenes y CEP](respaldos/crear_orden_y_cep_sql.py.bak).

### Webhook de Liquidación

El endpoint `POST /webhook` recibe notificaciones de STP y envía un POST JSON a `http://app.europiel.com.mx/api/pago/webhookstp`. Envía los campos `claveRastreo`, `id`, `estado`, `causaDevolucion` y `tsLiquidacion`. Si STP omite `causaDevolucion`, el servicio recibe `null`. El código de guardado anterior está en [el respaldo SQL del webhook](respaldos/webhook_sql.py.bak).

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
