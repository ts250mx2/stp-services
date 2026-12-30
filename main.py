from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from typing import Optional
from stp_client import STPClient
import webhook_log
import uvicorn
import config
import base64
import logging
import math
import os
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from secrets import compare_digest
from urllib.parse import urljoin, urlsplit
from cryptography.hazmat.primitives import serialization, hashes
from cryptography.hazmat.primitives.asymmetric import padding
import json
import requests


TOKEN_DIR = Path.home() / ".config" / "stp-services"
TOKEN_FILES = {
    "PAGO_BEARER_TOKEN": "pago.token",
    "WEBHOOK_BEARER_TOKEN": "webhook.token",
}


@lru_cache(maxsize=len(TOKEN_FILES))
def _token_archivo(ruta: Path) -> str:
    try:
        return ruta.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        # Una credencial ausente solo debe bloquear las rutas que la necesitan.
        return ""


def _leer_token(variable: str) -> str:
    valor = os.getenv(variable)
    if valor is not None:
        return valor.strip()
    return _token_archivo(TOKEN_DIR / TOKEN_FILES[variable])


def _token_configurado(variable: str) -> str:
    token = _leer_token(variable)
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        raise HTTPException(status_code=503, detail=f"Configuración inválida de {variable}")
    return token


@asynccontextmanager
async def lifespan(app: FastAPI):
    for variable in TOKEN_FILES:
        _leer_token(variable)
    try:
        yield
    finally:
        _token_archivo.cache_clear()


app = FastAPI(title="STP Payment Service", lifespan=lifespan)
client = STPClient()
bearer_orden = HTTPBearer(scheme_name="CrearOrdenBearer", auto_error=False)
logger = logging.getLogger("uvicorn.error")


async def verificar_bearer_orden(
    request: Request,
    credencial: Optional[HTTPAuthorizationCredentials] = Depends(bearer_orden),
) -> None:
    autorizaciones = request.headers.getlist("authorization")
    if (
        len(autorizaciones) != 1
        or credencial is None
        or not credencial.credentials.isascii()
        or not compare_digest(credencial.credentials, _token_configurado("PAGO_BEARER_TOKEN"))
    ):
        motivo = "BEARER_INVALIDO" if any(a.strip() for a in autorizaciones) else "SIN_BEARER"
        await registrar_intento_stp(request, motivo)
        raise HTTPException(
            status_code=401,
            detail="Token de acceso ausente o inválido",
            headers={"WWW-Authenticate": "Bearer"},
        )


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
    # FastAPI detecta el JSON mal formado antes de ejecutar las dependencias.
    if request.method == "POST" and ruta == "/crear-orden-stp" and any(
        error["type"] == "json_invalid" for error in exc.errors()
    ):
        try:
            await verificar_bearer_orden(request, await bearer_orden(request))
        except HTTPException as rechazo:
            return await http_exception_handler(request, rechazo)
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

    token = _token_configurado(variable)
    return {"Authorization": f"Bearer {token}"}


def post_pago_service(url: str, payload: dict, *, headers: dict, registro=None, timeout=10) -> requests.Response:
    if registro is not None and registro["ruta"] == "/webhook-cep":
        webhook_log.registrar_envio_cep(registro, url)
    try:
        response = requests.post(url, json=payload, headers=headers, timeout=timeout, allow_redirects=False)
    except requests.Timeout as exc:
        raise HTTPException(status_code=504, detail="El servicio de pagos tardó en responder") from exc
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail="Error de comunicación con el servicio de pagos") from exc

    if registro is not None:
        webhook_log.registrar_respuesta(registro, response)
    if not 200 <= response.status_code < 300:
        raise HTTPException(status_code=502, detail=f"El servicio de pagos respondió con HTTP {response.status_code}")
    return response


def _datos_intento_stp(datos: dict, request: Request, motivo: str) -> dict:
    # La autenticación falla antes de validar el modelo. Aceptar solo los campos de auditoría.
    def texto(campo, predeterminado=""):
        valor = datos.get(campo)
        return str(valor) if type(valor) in (str, int) else predeterminado

    def identificador(campo):
        try:
            return int(texto(campo))
        except ValueError:
            return 0

    try:
        monto = float(datos.get("monto", config.STP_MONTO))
        if not math.isfinite(monto):
            monto = 0.0
    except (TypeError, ValueError, OverflowError):
        monto = 0.0

    return {
        "nombreBeneficiario": texto("nombreBeneficiario"),
        "cuentaBeneficiario": texto("cuentaBeneficiario"),
        "tipoCuentaBeneficiario": texto("tipoCuentaBeneficiario", config.STP_TIPO_CUENTA_BENEFICIARIO),
        "institucionContraparte": texto("institucionContraparte", config.STP_INSTITUCION_CONTRAPARTE),
        "monto": monto,
        "conceptoPago": texto("conceptoPago", config.STP_CONCEPTO_PAGO),
        "id_sucursal": identificador("id_sucursal"),
        "id_bloque": identificador("id_bloque"),
        "ip_origen": request.client.host if request.client else "",
        "user_agent": request.headers.get("user-agent", ""),
        "motivo": motivo,
    }


async def registrar_intento_stp(request: Request, motivo: str) -> None:
    try:
        url = getattr(config, "REGISTRAR_INTENTO_STP_URL", None)
        if url is None:
            # Los servidores con config.py anterior ya tienen el destino de Pagos.
            url = urljoin(config.CREAR_ORDEN_STP_DB_URL, "/api/Pago/RegistrarIntentoSTP")
        headers = _headers_pago("PAGO_BEARER_TOKEN", url)
        try:
            datos = await request.json()
        except (ValueError, RecursionError):
            datos = {}
        payload = _datos_intento_stp(datos if isinstance(datos, dict) else {}, request, motivo)
        respuesta = await run_in_threadpool(
            post_pago_service, url, payload, headers=headers, timeout=3,
        )
        logger.info("RegistrarIntentoSTP motivo=%s http=%s", motivo, respuesta.status_code)
    except HTTPException as exc:
        logger.warning("Falló RegistrarIntentoSTP motivo=%s detalle=%s", motivo, exc.detail)
    except Exception as exc:
        # La auditoría nunca debe impedir el 401 ni revelar el cuerpo o las credenciales.
        logger.warning("Falló RegistrarIntentoSTP motivo=%s error=%s", motivo, type(exc).__name__)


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


@app.post(
    "/crear-orden-stp",
    response_model=CreateOrderResponse,
    dependencies=[Depends(verificar_bearer_orden)],
    responses={
        401: {"description": "Se requiere un Bearer válido"},
        503: {"description": "Configuración de acceso o de Pagos no disponible"},
    },
)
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
