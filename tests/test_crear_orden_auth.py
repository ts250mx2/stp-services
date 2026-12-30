import asyncio
import json
import os
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import requests

import main


CREAR = "https://pagos.test:8443/api/Pago/CrearOrdenSTPDB"
AUDITAR = "https://auditoria.test/api/Pago/RegistrarIntentoSTP"
ORDEN = {
    "nombreBeneficiario": "Prueba", "cuentaBeneficiario": "000000000000000001",
    "rfcCurpBeneficiario": "RFC-PRUEBA", "referenciaNumerica": "12345",
    "id_sucursal": 3, "id_bloque": 7,
}


class CrearOrdenAuthTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(main, "TOKEN_DIR", self.folder))
        stack.enter_context(patch.object(main.webhook_log, "LOG_DIR", self.folder / "logs"))
        stack.enter_context(patch.dict(
            os.environ,
            PAGO_BEARER_TOKEN="PRIVADO-pagos",
            WEBHOOK_BEARER_TOKEN="PRIVADO-webhooks",
        ))
        stack.enter_context(patch.object(main.config, "CREAR_ORDEN_STP_DB_URL", CREAR))
        stack.enter_context(patch.object(main.config, "REGISTRAR_INTENTO_STP_URL", AUDITAR, create=True))
        self.respuesta_auditoria = 204
        self.red = stack.enter_context(patch.object(requests.Session, "send", side_effect=self.responder))

    def responder(self, request, **kwargs):
        # Fallar la creación antes de obtener una clave, firmar o llamar a STP.
        status = 409 if request.url == CREAR else self.respuesta_auditoria
        if isinstance(status, Exception):
            raise status
        response = requests.Response()
        response.status_code = status
        response.request = request
        response.url = request.url
        response._content = b"" if status == 204 else b'{"detail":"PRIVADO-respuesta"}'
        return response

    async def post(self, *authorization, path="/crear-orden-stp", payload=ORDEN):
        self.red.reset_mock()
        headers = [
            (b"content-type", b"application/json"), (b"user-agent", b"Prueba ASGI/1.0"),
            (b"x-forwarded-for", b"198.51.100.77"),
        ]
        headers.extend((b"authorization", value.encode("latin-1")) for value in authorization)
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "method": "POST", "path": path, "scheme": "https",
            "headers": headers, "query_string": b"", "client": ("127.0.0.1", 12345),
            "server": ("test", 443),
        }
        messages = []
        received = False

        async def receive():
            nonlocal received
            if received:
                await asyncio.Event().wait()
            received = True
            return {"type": "http.request", "body": json.dumps(payload).encode()}

        async def send(message):
            messages.append(message)

        await asyncio.wait_for(main.app(scope, receive, send), timeout=5)
        self.assertNotIn(b"PRIVADO", b"".join(m.get("body", b"") for m in messages))
        return messages[0]["status"], dict(messages[0]["headers"])

    def comprobar_post_unico(self, url, token):
        self.red.assert_called_once()
        envio = self.red.call_args
        request = envio.args[0]
        self.assertEqual((request.method, request.url), ("POST", url))
        self.assertEqual(request.headers["Authorization"], f"Bearer {token}")
        self.assertIs(envio.kwargs["allow_redirects"], False)
        return json.loads(request.body)

    async def comprobar_rechazo(self, *values, motivo="BEARER_INVALIDO", payload=ORDEN,
                                destino=AUDITAR, token="PRIVADO-pagos"):
        status, headers = await self.post(*values, payload=payload)
        self.assertEqual(status, 401)
        self.assertEqual(headers.get(b"www-authenticate"), b"Bearer")
        datos = self.comprobar_post_unico(destino, token)
        timeout = self.red.call_args.kwargs["timeout"]
        for valor in timeout if isinstance(timeout, tuple) else (timeout,):
            self.assertGreater(valor, 0)
            self.assertLess(valor, 10)
        self.assertNotIn("PRIVADO", json.dumps(datos))
        self.assertEqual(datos["motivo"], motivo)
        self.assertEqual(datos["ip_origen"], "127.0.0.1")
        self.assertEqual(datos["user_agent"], "Prueba ASGI/1.0")
        return datos

    async def test_sin_bearer_registra_solo_los_once_campos_con_valores_por_defecto(self):
        for values in ((), ("",), ("   ",)):
            with self.subTest(values=values):
                datos = await self.comprobar_rechazo(*values, motivo="SIN_BEARER")
                self.assertEqual(datos, {
                    "nombreBeneficiario": ORDEN["nombreBeneficiario"],
                    "cuentaBeneficiario": ORDEN["cuentaBeneficiario"],
                    "tipoCuentaBeneficiario": main.config.STP_TIPO_CUENTA_BENEFICIARIO,
                    "institucionContraparte": main.config.STP_INSTITUCION_CONTRAPARTE,
                    "monto": float(main.config.STP_MONTO),
                    "conceptoPago": main.config.STP_CONCEPTO_PAGO,
                    "id_sucursal": 3, "id_bloque": 7, "ip_origen": "127.0.0.1",
                    "user_agent": "Prueba ASGI/1.0", "motivo": "SIN_BEARER",
                })

    async def test_conserva_valores_declarados_sin_aceptar_suplantacion_ni_campos_extra(self):
        declarados = {
            "nombreBeneficiario": "Beneficiario de prueba", "cuentaBeneficiario": "000000000000000002",
            "tipoCuentaBeneficiario": "40", "institucionContraparte": "00000",
            "monto": 15000.00, "conceptoPago": "PRUEBA AUDITORIA STP", "id_sucursal": 0, "id_bloque": 17,
        }
        payload = dict(ORDEN, **declarados, ip_origen="198.51.100.8", user_agent="PRIVADO-falso",
                       motivo="SIN_BEARER", Authorization="PRIVADO-cuerpo", firma="PRIVADO-firma")
        datos = await self.comprobar_rechazo("Bearer PRIVADO-falso", payload=payload)
        self.assertEqual(datos, {
            **declarados, "ip_origen": "127.0.0.1", "user_agent": "Prueba ASGI/1.0",
            "motivo": "BEARER_INVALIDO",
        })

    async def test_esquema_invalido_y_token_de_webhooks_solo_generan_auditoria(self):
        for values in (
            ("Basic PRIVADO-pagos",), ("Bearer",), ("Bearer PRIVADO-invalido",),
            ("Bearer PRIVADO-inválido",), ("Bearer PRIVADO-pagos extra",),
            ("Bearer PRIVADO-webhooks",),
        ):
            with self.subTest(values=values):
                await self.comprobar_rechazo(*values)

    async def test_rechaza_authorization_duplicado_incluso_con_un_token_correcto(self):
        valid = "Bearer PRIVADO-pagos"
        invalid = "Bearer PRIVADO-invalido"
        for values in ((valid, valid), (valid, invalid), (invalid, valid)):
            with self.subTest(values=values):
                await self.comprobar_rechazo(*values)

    async def test_sin_url_explicita_usa_el_origen_de_creacion_incluido_el_puerto(self):
        with patch.dict(vars(main.config)):
            del main.config.REGISTRAR_INTENTO_STP_URL
            await self.comprobar_rechazo(
                motivo="SIN_BEARER", destino="https://pagos.test:8443/api/Pago/RegistrarIntentoSTP",
            )

    async def test_no_expone_credenciales_con_url_insegura_de_auditoria(self):
        for url in ("http://pagos.test/api", "https://PRIVADO-user:PRIVADO-pass@pagos.test/api"):
            with self.subTest(url=url), patch.object(main.config, "REGISTRAR_INTENTO_STP_URL", url):
                with self.assertLogs(main.logger, level="WARNING") as logs:
                    status, headers = await self.post("Bearer PRIVADO-incorrecto")
                self.assertNotIn("PRIVADO", "".join(logs.output))
                self.assertEqual(status, 401)
                self.assertEqual(headers.get(b"www-authenticate"), b"Bearer")
                self.red.assert_not_called()

    async def test_error_de_auditoria_no_cambia_el_401_ni_provoca_reintentos(self):
        for respuesta in (500, requests.Timeout("PRIVADO-tiempo"), requests.ConnectionError("PRIVADO-red")):
            with self.subTest(respuesta=respuesta):
                self.respuesta_auditoria = respuesta
                with self.assertLogs(main.logger, level="WARNING") as logs:
                    await self.comprobar_rechazo("Bearer PRIVADO-incorrecto")
                self.assertNotIn("PRIVADO", "".join(logs.output))

    async def test_sin_configuracion_no_acepta_una_credencial_presentada(self):
        del os.environ["PAGO_BEARER_TOKEN"]
        async with main.app.router.lifespan_context(main.app):
            status, _ = await self.post("Bearer PRIVADO-pagos")
        self.assertEqual(status, 503)
        self.red.assert_not_called()

    async def test_configuracion_invalida_no_usa_el_archivo_como_alternativa(self):
        (self.folder / "pago.token").write_text("PRIVADO-pagos\n", encoding="utf-8")
        for token in ("", "   ", "Bearer PRIVADO-pagos", "PRIVADO-pagos\nX-Agregado: 1"):
            with self.subTest(token=token):
                os.environ["PAGO_BEARER_TOKEN"] = token
                status, _ = await self.post("Bearer PRIVADO-pagos")
                self.assertEqual(status, 503)
                self.red.assert_not_called()

    async def test_objeto_vacio_permite_comprobar_el_acceso_sin_crear_orden(self):
        await self.comprobar_rechazo(motivo="SIN_BEARER", payload={})
        status, _ = await self.post("Bearer PRIVADO-pagos", payload={})
        self.assertEqual(status, 422)
        self.red.assert_not_called()

    async def test_el_mismo_token_autoriza_la_entrada_y_la_llamada_a_pagos(self):
        status, _ = await self.post("Bearer PRIVADO-pagos")
        self.assertEqual(status, 502)  # El 409 simulado se traduce a 502.
        self.comprobar_post_unico(CREAR, "PRIVADO-pagos")

    async def test_acepta_token_del_archivo_y_respeta_prioridad_del_entorno(self):
        (self.folder / "pago.token").write_text("PRIVADO-archivo\n", encoding="utf-8")
        await self.comprobar_rechazo("Bearer PRIVADO-archivo")
        status, _ = await self.post("Bearer PRIVADO-pagos")
        self.assertEqual(status, 502)
        self.comprobar_post_unico(CREAR, "PRIVADO-pagos")
        del os.environ["PAGO_BEARER_TOKEN"]
        async with main.app.router.lifespan_context(main.app):
            await self.comprobar_rechazo("Bearer PRIVADO-pagos", token="PRIVADO-archivo")
            status, _ = await self.post("Bearer PRIVADO-archivo")
        self.assertEqual(status, 502)
        self.comprobar_post_unico(CREAR, "PRIVADO-archivo")

    async def test_las_demas_rutas_siguen_validando_el_cuerpo_sin_este_bearer(self):
        for path in ("/webhook", "/webhook-cep", "/registrar-pago"):
            with self.subTest(path=path):
                status, _ = await self.post(path=path, payload=[])
                self.assertEqual(status, 422)
                self.red.assert_not_called()
