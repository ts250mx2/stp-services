"""Bitácora local de las notificaciones de liquidación y CEP."""

import json
import logging
import re
from contextlib import contextmanager
from datetime import datetime
from ipaddress import ip_address
from pathlib import Path
from threading import Lock
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException


LOG_DIR = Path(__file__).resolve().parent / "logs"
ARCHIVOS = {"/webhook": "webhook_stp", "/webhook-cep": "webhook_cep"}
_lock = Lock()
_logger = logging.getLogger(__name__)


def _escribir(evento, datos):
    ahora = datetime.now().astimezone()
    linea = json.dumps({
        "fecha": ahora.isoformat(timespec="milliseconds"),
        "evento": evento,
        **datos,
    }, ensure_ascii=False) + "\n"
    archivos = [ARCHIVOS[datos["ruta"]]]
    if datos.get("error"):
        archivos.append("errores")

    with _lock:
        for nombre in archivos:
            try:
                LOG_DIR.mkdir(parents=True, exist_ok=True)
                ruta = LOG_DIR / f"{nombre}_{ahora.date()}.log"
                with ruta.open("a", encoding="utf-8") as archivo:
                    archivo.write(linea)
            except OSError:
                # Un fallo del disco no debe provocar un reintento del pago.
                _logger.warning("No se pudo escribir el log %s. %s", nombre, linea.rstrip())


def _datos(ruta, peticion):
    datos = {"id_solicitud": uuid4().hex, "ruta": ruta}
    if peticion is not None and peticion.client:
        try:
            datos["ip"] = str(ip_address(peticion.client.host))
        except ValueError:
            pass
    return datos


def registrar_validacion(ruta, peticion, errores):
    campos = set()
    for error in errores:
        loc = error.get("loc", ())
        if len(loc) > 1 and loc[0] == "body" and isinstance(loc[1], str):
            campos.add(loc[1])
    _escribir("resultado", {
        **_datos(ruta, peticion), "http_local": 422, "http_pagos": None,
        "error": "validacion", "campos_invalidos": sorted(campos) or ["body"],
    })


def registrar_envio_cep(datos, url):
    """Dejar constancia del intento antes de abrir la conexión a la API de pagos."""
    try:
        partes = urlsplit(url)
        host = partes.netloc.rsplit("@", 1)[-1]
        destino = f"{partes.scheme}://{host}{partes.path}" if host else "[omitido]"
    except ValueError:
        destino = "[omitido]"

    _escribir("envio_cep", {**datos, "metodo": "POST", "destino": destino})
    logging.getLogger("uvicorn").info(
        "envio_cep POST %s id_solicitud=%s clave_rastreo=%s",
        destino, datos["id_solicitud"], datos["clave_rastreo"],
    )


def registrar_respuesta(datos, respuesta):
    """Conservar sólo indicadores conocidos, nunca el cuerpo ni el mensaje libre."""
    datos["http_pagos"] = respuesta.status_code
    if not 200 <= respuesta.status_code < 300:
        datos["error"] = "http_pagos"
        return
    if not respuesta.content:
        datos["formato_pagos"] = "vacio"
        return
    if len(respuesta.content) > 65536:
        datos["formato_pagos"] = "sin_inspeccionar"
        return
    try:
        contenido = json.loads(respuesta.content)
    except (ValueError, RecursionError):
        datos["formato_pagos"] = "no_json"
        return
    datos["formato_pagos"] = "json"
    if not isinstance(contenido, dict):
        return
    indicadores = {k.lower(): v for k, v in contenido.items()}
    exito = indicadores.get("exito")
    filas = indicadores.get("filas", indicadores.get("filasafectadas"))
    if isinstance(exito, bool):
        datos["exito"] = exito
    if type(filas) is int:
        datos["filas"] = filas
    if exito is False or indicadores.get("error"):
        datos["error"] = "error_reportado_por_pagos"
    elif datos.get("filas") == 0:
        datos["error"] = "sin_filas_afectadas"


@contextmanager
def registro_webhook(ruta, peticion, clave):
    inicio = perf_counter()
    datos = _datos(ruta, peticion)
    es_clave = re.fullmatch(r"[A-Za-z0-9_-]{1,64}", clave) and not re.fullmatch(r"\d{18}", clave)
    datos["clave_rastreo"] = clave if es_clave else "[omitida]"
    _escribir("recepcion", datos)
    try:
        yield datos
    except HTTPException as exc:
        datos["http_local"] = exc.status_code
        motivo = {503: "configuracion", 504: "timeout"}.get(exc.status_code, "comunicacion")
        datos.setdefault("error", motivo)
        raise
    except Exception:
        datos.update(http_local=500, error="interno")
        raise
    else:
        datos["http_local"] = 200
    finally:
        datos.setdefault("http_pagos", None)
        datos["duracion_ms"] = round((perf_counter() - inicio) * 1000, 2)
        _escribir("resultado", datos)
