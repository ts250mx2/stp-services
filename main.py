from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from typing import Optional
from stp_client import STPClient
import webhook_log
import uvicorn
import config
import base64
import os
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from cryptography.hazmat.primitives import serialization, hashes
from cryptography.hazmat.primitives.asymmetric import padding
import json
import requests


TOKEN_DIR = Path.home() / ".config" / "stp-services"
TOKEN_FILES = {
    "PAGO_BEARER_TOKEN": "pago.token",
    "WEBHOOK_BEARER_TOKEN": "webhook.token",
}


@lru_cache(maxsize=2)
def _token_archivo(ruta: Path) -> str:
    try:
        return ruta.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        # Una credencial ausente solo debe bloquear las rutas que la necesitan.
        return ""


def _token_pago(variable: str) -> str:
    valor = os.getenv(variable)
    if valor is not None:
        return valor.strip()
    return _token_archivo(TOKEN_DIR / TOKEN_FILES[variable])


@asynccontextmanager
async def lifespan(app: FastAPI):
    for variable in TOKEN_FILES:
        _token_pago(variable)
    try:
        yield
    finally:
        _token_archivo.cache_clear()


app = FastAPI(title="STP Payment Service", lifespan=lifespan)
client = STPClient()

class PaymentOrder(BaseModel):
    claveRastreo: Optional[str] =""
    conceptoPago: Optional[str] = config.STP_CONCEPTO_PAGO
    conceptoPago2: Optional[str] = ""
    cuentaOrdenante: Optional[str] = config.STP_CUENTA_ORDENANTE
    cuentaBeneficiario: str = ""
    empresa: Optional[str] = config.STP_EMPRESA
    fechaOperacion: Optional[str] = ""
    folioOrigen: Optional[str] = ""
    institucionContraparte: Optional[str] = config.STP_INSTITUCION_CONTRAPARTE
    institucionOperante: Optional[str] = config.STP_INSTITUCION_OPERANTE
    monto: Optional[str] = config.STP_MONTO
    nombreBeneficiario: str = ""
    nombreOrdenante: Optional[str] = config.STP_NOMBRE_ORDENANTE
    referenciaNumerica: str = "0"
    rfcCurpBeneficiario: Optional[str] = "ND"
    rfcCurpOrdenante: Optional[str] = config.STP_RFC_CURP_ORDENANTE
    tipoCuentaBeneficiario: Optional[str] = config.STP_TIPO_CUENTA_BENEFICIARIO
    tipoCuentaOrdenante: Optional[str] = config.STP_TIPO_CUENTA_ORDENANTE
    tipoCuentaBeneficiario2: Optional[str] = ""
    nombreBeneficiario2: Optional[str] = ""
    cuentaBeneficiario2: Optional[str] = ""
    rfcCurpBeneficiario2: Optional[str] = ""
    emailBeneficiario: Optional[str] = ""
    claveCatUsuario1: Optional[str] = ""
    claveCatUsuario2: Optional[str] = ""
    clavePago: Optional[str] = ""
    referenciaCobranza: Optional[str] = ""
    tipoOperacion: Optional[str] = ""
    topologia: Optional[str] = ""
    usuario: Optional[str] = ""
    medioEntrega: Optional[str] = ""
    prioridad: Optional[str] = ""
    iva: Optional[str] = ""   
    tipoPago: Optional[str] = config.STP_TIPO_PAGO
    latitud: Optional[str] = "0.0"
    longitud: Optional[str] = "0.0"
    id_sucursal: Optional[int] = 0
    id_bloque: Optional[int] = 0
    firma: Optional[str] = ""

class WebhookRequest(BaseModel):
    id: int
    empresa: str
    claveRastreo: str
    estado: str
    causaDevolucion: Optional[str] = None
    tsLiquidacion: str

class CEPRequest(BaseModel):
    rfcCep: str
    urlCEP: str
    nombreCep: str
    empresa: str
    fechaOperacion: str
    sello: str
    claveRastreo: str
    cuentaBeneficiario: str

class CreateOrderRequest(BaseModel):
    nombreBeneficiario: str
    cuentaBeneficiario: str
    rfcCurpBeneficiario: str
    referenciaNumerica: str
    id_sucursal: int
    id_bloque: int
    institucionContraparte: Optional[str] = config.STP_INSTITUCION_CONTRAPARTE

class CreateOrderResponse(BaseModel):
    clave_rastreo: str = ""
    id_orden_stp: int = 0



class WebhookResponse(BaseModel):
    mensaje: str


@app.exception_handler(RequestValidationError)
async def registrar_error_validacion(request: Request, exc: RequestValidationError):
    ruta = getattr(request.scope.get("route"), "path", request.scope["path"])
    if request.method == "POST" and ruta in webhook_log.ARCHIVOS:
        await run_in_threadpool(webhook_log.registrar_validacion, ruta, request, exc.errors())
    return await request_validation_exception_handler(request, exc)


def _headers_pago(variable: str, *urls: str) -> dict:
    for url in urls:
        try:
            destino = urlsplit(url)
            seguro = destino.scheme == "https" and destino.hostname and destino.username is None
        except ValueError:
            seguro = False
        if not seguro:
            raise HTTPException(status_code=503, detail="Pagos requiere HTTPS sin credenciales en la URL")

    token = _token_pago(variable)
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        raise HTTPException(status_code=503, detail=f"Configuración inválida de {variable}")
    return {"Authorization": f"Bearer {token}"}


def post_pago_service(url: str, payload: dict, *, headers: dict, registro=None) -> requests.Response:
    if registro is not None and registro["ruta"] == "/webhook-cep":
        webhook_log.registrar_envio_cep(registro, url)
    try:
        response = requests.post(url, json=payload, headers=headers, timeout=10, allow_redirects=False)
    except requests.Timeout as exc:
        raise HTTPException(status_code=504, detail="El servicio de pagos tardó en responder") from exc
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail="Error de comunicación con el servicio de pagos") from exc

    if registro is not None:
        webhook_log.registrar_respuesta(registro, response)
    if not 200 <= response.status_code < 300:
        raise HTTPException(status_code=502, detail=f"El servicio de pagos respondió con HTTP {response.status_code}")
    return response


@app.post("/registrar-pago")
async def registrar_pago(order: PaymentOrder):
    """
    Endpoint para registrar una orden de pago en STP.
    Recibe el JSON con los datos y la firma pre-calculada.
    """
    payload = order.model_dump()
    result = client.registrar_orden_pago(payload)
    
    if "error" in result:
        raise HTTPException(status_code=500, detail=result["error"])
    
    return result

@app.post("/webhook", response_model=WebhookResponse)
def webhook(request: WebhookRequest, http_request: Request = None):
    """
    Endpoint de Webhook para recibir notificaciones de liquidación de STP.
    """
    payload = request.model_dump(include={
        "claveRastreo", "id", "estado", "causaDevolucion", "tsLiquidacion"
    })
    with webhook_log.registro_webhook("/webhook", http_request, request.claveRastreo) as registro:
        headers = _headers_pago("WEBHOOK_BEARER_TOKEN", config.WEBHOOK_STP_URL)
        post_pago_service(config.WEBHOOK_STP_URL, payload, headers=headers, registro=registro)
    return {"mensaje": "recibido"}

@app.post("/webhook-cep", response_model=WebhookResponse)
def webhook_cep(request: CEPRequest, http_request: Request = None):
    """Reenvía el Comprobante Electrónico de Pago al servicio de pagos."""
    with webhook_log.registro_webhook("/webhook-cep", http_request, request.claveRastreo) as registro:
        headers = _headers_pago("WEBHOOK_BEARER_TOKEN", config.WEBHOOK_CEP_URL)
        post_pago_service(config.WEBHOOK_CEP_URL, request.model_dump(), headers=headers, registro=registro)
    return {"mensaje": "recibido"}


def crear_orden_en_servicio(order_data: PaymentOrder, headers: dict) -> str:
    payload = order_data.model_dump(include={
        "nombreBeneficiario", "cuentaBeneficiario", "tipoCuentaBeneficiario",
        "rfcCurpBeneficiario", "institucionContraparte", "nombreOrdenante",
        "cuentaOrdenante", "tipoCuentaOrdenante", "rfcCurpOrdenante",
        "institucionOperante", "empresa", "conceptoPago", "monto", "tipoPago",
        "id_sucursal", "id_bloque",
    })
    response = post_pago_service(config.CREAR_ORDEN_STP_DB_URL, payload, headers=headers)
    try:
        data = response.json()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="CrearOrdenSTPDB devolvió un JSON inválido") from exc

    if isinstance(data, dict):
        clave = data.get("claveRastreo") or data.get("clave_rastreo")
        if isinstance(clave, str) and clave.strip():
            return clave
    raise HTTPException(status_code=502, detail="CrearOrdenSTPDB no devolvió una clave de rastreo válida")


@app.post("/crear-orden-stp", response_model=CreateOrderResponse)
def crear_orden_stp(request_in: CreateOrderRequest):
    # Validar ambos destinos antes de iniciar una orden que podría mover dinero.
    headers_pago = _headers_pago(
        "PAGO_BEARER_TOKEN", config.CREAR_ORDEN_STP_DB_URL, config.ACTUALIZAR_ORDEN_STP_DB_URL
    )
    order_data = PaymentOrder(**request_in.model_dump())
    order_data.claveRastreo = crear_orden_en_servicio(order_data, headers_pago)

    # Generar cadena original
    fields = [
        order_data.institucionContraparte, order_data.empresa, order_data.fechaOperacion,
        order_data.folioOrigen, order_data.claveRastreo, order_data.institucionOperante,
        order_data.monto, order_data.tipoPago, order_data.tipoCuentaOrdenante,
        order_data.nombreOrdenante, order_data.cuentaOrdenante, order_data.rfcCurpOrdenante,
        order_data.tipoCuentaBeneficiario, order_data.nombreBeneficiario, order_data.cuentaBeneficiario,
        order_data.rfcCurpBeneficiario, order_data.emailBeneficiario, order_data.tipoCuentaBeneficiario2,
        order_data.nombreBeneficiario2, order_data.cuentaBeneficiario2, order_data.rfcCurpBeneficiario2,
        order_data.conceptoPago, order_data.conceptoPago2, order_data.claveCatUsuario1,
        order_data.claveCatUsuario2, order_data.clavePago, order_data.referenciaCobranza,
        order_data.referenciaNumerica, order_data.tipoOperacion, order_data.topologia,
        order_data.usuario, order_data.medioEntrega, order_data.prioridad, order_data.iva
    ]
    cadena_original = "||" + "|".join(str(f) if f is not None else "" for f in fields) + "||"
    print(f"Cadena Original STP: {cadena_original}")

    # Generar firma
    try:
        if os.path.exists(config.STP_CERT_PATH):
            with open(config.STP_CERT_PATH, "rb") as key_file:
                private_key = serialization.load_pem_private_key(
                    key_file.read(),
                    password=config.STP_CERT_PASSWORD.encode() if config.STP_CERT_PASSWORD else None
                )

            signature = private_key.sign(
                cadena_original.encode('utf-8'),
                padding.PKCS1v15(),
                hashes.SHA256()
            )
            order_data.firma = base64.b64encode(signature).decode('utf-8')
        else:
            print(f"Advertencia: No se encontró el certificado en {config.STP_CERT_PATH}")
    except Exception as sign_error:
        print(f"Error al generar la firma: {sign_error}")

    print(f"Firma STP Final: {order_data.firma}")

    # Consumir el servicio de registro de STP
    endpoint_registro = config.STP_WEBSERVICE_URL #"https://demo.stpmex.com:7024/speiws/rest/ordenPago/registra"

    # Filtrar campos vacíos o nulos
    payload_data = {k: v for k, v in order_data.model_dump().items() if v is not None and v != ""}
    payload_json = json.dumps(payload_data, indent=None)

    print("\n--- Request JSON para Postman ---")
    print(payload_json)
    print("---------------------------------\n")

    try:
        response = requests.put(
            endpoint_registro,
            headers={"Content-Type": "application/json"},
            data=payload_json,
            verify=False
        )
        print(f"Respuesta STP - Status Code: {response.status_code}")
        print(f"Respuesta STP - Body: {response.text}")

        response_json = response.json()
        result = CreateOrderResponse(
            clave_rastreo=order_data.claveRastreo,
            id_orden_stp=response_json["resultado"]["id"],
        )
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=500, detail="No se obtuvo el ID de la orden de STP") from exc

    try:
        post_pago_service(config.ACTUALIZAR_ORDEN_STP_DB_URL, result.model_dump(), headers=headers_pago)
    except HTTPException as exc:
        # STP ya registró el pago. Devolver su ID evita inducir un segundo registro.
        print(f"Falló ActualizarOrdenSTPDB: clave_rastreo={result.clave_rastreo}, "
              f"id_orden_stp={result.id_orden_stp}, detalle={exc.detail}")

    return result


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
