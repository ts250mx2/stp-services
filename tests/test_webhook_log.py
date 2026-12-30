import asyncio
import json
import os
import unittest
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import requests

import main
import webhook_log


STP = {
    "id": 42, "empresa": "Prueba", "claveRastreo": "RASTREO-42",
    "estado": "Liquidado", "tsLiquidacion": "20260101123000",
    "causaDevolucion": "PRIVADO-causa",
}
CEP = {
    "empresa": "Prueba", "claveRastreo": "RASTREO-42", "fechaOperacion": "20260101",
    "rfcCep": "PRIVADO-rfc", "nombreCep": "PRIVADO-nombre", "sello": "PRIVADO-sello",
    "urlCEP": "https://example.test/PRIVADO-url", "cuentaBeneficiario": "100000000000000009",
}


class WebhookLogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.directory = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(main, "TOKEN_DIR", self.directory))
        stack.enter_context(patch.dict(
            os.environ,
            PAGO_BEARER_TOKEN="PRIVADO-ordenes",
            WEBHOOK_BEARER_TOKEN="PRIVADO-webhooks",
        ))
        stack.enter_context(patch.object(webhook_log, "LOG_DIR", self.directory))
        self.http = stack.enter_context(patch.object(requests.adapters.HTTPAdapter, "send"))

    async def post(self, path, payload, status=204, body=None, *, authorization=None):
        response = requests.Response()
        response.status_code = status
        response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
        if body is None:
            response._content = b""
        self.http.return_value = response
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "method": "POST", "path": path, "scheme": "http",
            "headers": [(b"content-type", b"application/json")], "query_string": b"",
            "client": ("127.0.0.1", 12345), "server": ("test", 80),
        }
        if authorization is not None:
            scope["headers"].append((b"authorization", authorization))
        messages = []
        received = False

        async def receive():
            nonlocal received
            if received:
                await asyncio.Event().wait()
            received = True
            raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            return {"type": "http.request", "body": raw}

        async def send(message):
            messages.append(message)

        await asyncio.wait_for(main.app(scope, receive, send), timeout=5)
        content = b"".join(m.get("body", b"") for m in messages)
        return messages[0]["status"], json.loads(content)

    def records(self, prefix):
        entries = []
        for path in sorted(self.directory.glob(f"{prefix}_????-??-??.log")):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("PRIVADO", text)
            self.assertNotIn(CEP["cuentaBeneficiario"], text)
            entries.extend(json.loads(line) for line in text.splitlines())
        return entries

    def check_result(self, path, local, remote, failed):
        prefix = "webhook_cep" if path == "/webhook-cep" else "webhook_stp"
        expected = ["recepcion", "envio_cep", "resultado"] if path == "/webhook-cep" else ["recepcion", "resultado"]
        records = self.records(prefix)[-len(expected):]
        self.assertEqual([entry["evento"] for entry in records], expected)
        start, end = records[0], records[-1]
        self.assertTrue(start["id_solicitud"])
        self.assertEqual(start["ip"], "127.0.0.1")
        for entry in records:
            self.assertEqual(entry["id_solicitud"], start["id_solicitud"])
            self.assertEqual(entry["ruta"], path)
            self.assertEqual(entry["clave_rastreo"], "RASTREO-42")
        self.assertEqual(end["http_local"], local)
        self.assertEqual(end["http_pagos"], remote)
        self.assertGreaterEqual(end["duracion_ms"], 0)
        self.assertEqual(bool(end.get("error")), failed)
        if failed:
            self.assertEqual(self.records("errores")[-1], end)

    async def test_ambos_webhooks_funcionan_sin_token_de_ordenes_y_separan_los_logs(self):
        del os.environ["PAGO_BEARER_TOKEN"]
        for path, payload in (("/webhook", STP), ("/webhook-cep", CEP)):
            self.assertEqual(await self.post(path, payload), (200, {"mensaje": "recibido"}))
            request = self.http.call_args.args[0]
            self.assertEqual(request.headers["Authorization"], "Bearer PRIVADO-webhooks")
            self.check_result(path, 200, 204, False)
        self.assertEqual(len(self.records("webhook_stp")), 2)
        self.assertEqual(len(self.records("webhook_cep")), 3)
        self.assertEqual(self.records("errores"), [])

    async def check_config_error(self, path, payload):
        status, body = await self.post(path, payload)
        self.assertEqual(status, 503)
        self.assertNotIn("PRIVADO", json.dumps(body))
        self.http.assert_not_called()
        prefix = "webhook_cep" if path == "/webhook-cep" else "webhook_stp"
        records = self.records(prefix)
        self.assertNotIn("envio_cep", [entry["evento"] for entry in records])
        result = records[-1]
        self.assertEqual(result["evento"], "resultado")
        self.assertEqual(result["error"], "configuracion")
        self.assertEqual(result["http_local"], 503)
        self.assertIsNone(result["http_pagos"])
        self.assertEqual(self.records("errores")[-1], result)

    async def test_token_de_ordenes_no_sustituye_al_token_de_webhooks(self):
        del os.environ["WEBHOOK_BEARER_TOKEN"]
        for path, payload in (("/webhook", STP), ("/webhook-cep", CEP)):
            with self.subTest(path=path):
                await self.check_config_error(path, payload)

    async def test_rechaza_url_de_webhook_http_o_con_credenciales_sin_enviar(self):
        for path, payload, setting in (
            ("/webhook", STP, "WEBHOOK_STP_URL"), ("/webhook-cep", CEP, "WEBHOOK_CEP_URL"),
        ):
            for url in ("http://pagos.test/api", "https://PRIVADO-user:PRIVADO-pass@pagos.test/api"):
                with self.subTest(path=path, url=url), patch.object(main.config, setting, url):
                    await self.check_config_error(path, payload)

    async def test_envio_cep_ya_esta_en_disco_al_iniciar_post_aunque_haya_timeout(self):
        url = "https://pagos.test:8443/api/WebhookCEP?token=PRIVADO#PRIVADO"

        def interceptar(destino, **kwargs):
            self.assertEqual(destino, url)
            self.assertEqual(kwargs["json"], CEP)
            records = self.records("webhook_cep")
            self.assertEqual([entry["evento"] for entry in records], ["recepcion", "envio_cep"])
            envio = records[-1]
            self.assertEqual(envio["metodo"], "POST")
            self.assertEqual(envio["destino"], "https://pagos.test:8443/api/WebhookCEP")
            self.assertNotIn("http_local", envio)
            self.assertNotIn("http_pagos", envio)
            raise requests.Timeout("PRIVADO-tiempo")

        with patch.object(main.config, "WEBHOOK_CEP_URL", url), \
                patch.object(requests, "post", side_effect=interceptar) as post:
            status, _ = await self.post("/webhook-cep", CEP)
        post.assert_called_once()
        self.assertEqual(status, 504)
        self.check_result("/webhook-cep", 504, None, True)

    async def test_rechazo_del_servicio_conserva_codigo_original(self):
        for path, payload in (("/webhook", STP), ("/webhook-cep", CEP)):
            for remote in (401, 403, 422):
                with self.subTest(path=path, remote=remote):
                    status, body = await self.post(path, payload, remote, {"detail": "PRIVADO-error"})
                    self.assertEqual(status, 502)
                    self.assertNotIn("PRIVADO", json.dumps(body))
                    self.check_result(path, 502, remote, True)

    async def test_timeout_y_fallo_de_conexion_sin_respuesta_http(self):
        for exc, expected in ((requests.Timeout, 504), (requests.ConnectionError, 502)):
            with self.subTest(exc=exc):
                self.http.side_effect = exc("PRIVADO-red")
                status, _ = await self.post("/webhook", STP)
                self.assertEqual(status, expected)
                self.check_result("/webhook", expected, None, True)

    async def test_error_de_negocio_en_200_conserva_el_acuse(self):
        for body in ({"exito": False, "mensaje": "PRIVADO-error"}, {"filas": 0}):
            with self.subTest(body=body):
                result = await self.post("/webhook-cep", CEP, 200, body)
                self.assertEqual(result, (200, {"mensaje": "recibido"}))
                self.check_result("/webhook-cep", 200, 200, True)

    async def test_clave_con_saltos_de_linea_no_contamina_la_bitacora(self):
        status, _ = await self.post("/webhook", dict(STP, claveRastreo="X\nPRIVADO-clave"))
        self.assertEqual(status, 200)
        records = self.records("webhook_stp")
        self.assertEqual(len(records), 2)
        self.assertEqual(records[-1]["clave_rastreo"], "[omitida]")

    async def test_422_local_informa_campos_sin_reenviar_ni_exponer_valores(self):
        payload = dict(CEP, fechaOperacion={"invalido": "PRIVADO-valor"})
        del payload["sello"]
        status, _ = await self.post("/webhook-cep", payload)
        self.assertEqual(status, 422)
        self.http.assert_not_called()
        records = self.records("webhook_cep")
        self.assertNotIn("envio_cep", [entry["evento"] for entry in records])
        result = records[-1]
        self.assertEqual(result["evento"], "resultado")
        self.assertEqual(result["http_local"], 422)
        self.assertIsNone(result["http_pagos"])
        self.assertTrue(result["error"])
        self.assertCountEqual(result["campos_invalidos"], ["fechaOperacion", "sello"])
        self.assertEqual(self.records("errores")[-1], result)

    async def test_json_incompleto_y_error_en_otra_ruta(self):
        incompleto = b'{"dato":"PRIVADO"'
        status, _ = await self.post("/webhook", incompleto)
        self.assertEqual(status, 422)
        status, _ = await self.post("/crear-orden-stp", incompleto, authorization=b"Bearer PRIVADO-ordenes")
        self.assertEqual(status, 422)
        self.http.assert_not_called()
        self.assertEqual(len(self.records("errores")), 1)
        self.assertEqual(self.records("webhook_stp")[0]["campos_invalidos"], ["body"])

    async def test_json_incompleto_sin_bearer_solo_registra_el_intento(self):
        url = "https://pagos.test/api/Pago/RegistrarIntentoSTP"
        with patch.object(main.config, "REGISTRAR_INTENTO_STP_URL", url, create=True):
            status, _ = await self.post("/crear-orden-stp", b'{"dato":"PRIVADO"')
        self.assertEqual(status, 401)
        self.http.assert_called_once()
        envio = self.http.call_args.args[0]
        self.assertEqual(envio.url, url)
        self.assertEqual(envio.headers["Authorization"], "Bearer PRIVADO-ordenes")
        self.assertEqual(json.loads(envio.body)["motivo"], "SIN_BEARER")
        self.assertNotIn(b"PRIVADO", envio.body)
        self.assertFalse(self.records("errores"))

    async def test_cambio_de_dia_y_respuesta_no_json(self):
        with patch.object(webhook_log, "datetime") as reloj:
            reloj.now.side_effect = [
                datetime(2026, 12, 31, 23, 59, 58), datetime(2026, 12, 31, 23, 59, 59),
                datetime(2027, 1, 1),
            ]
            status, _ = await self.post("/webhook-cep", CEP, 200, b"<html>PRIVADO</html>")
        self.assertEqual(status, 200)
        self.assertTrue((self.directory / "webhook_cep_2026-12-31.log").exists())
        self.assertTrue((self.directory / "webhook_cep_2027-01-01.log").exists())
        self.check_result("/webhook-cep", 200, 200, False)
        self.assertEqual(self.records("webhook_cep")[-1]["formato_pagos"], "no_json")

    async def test_sin_permisos_envia_a_consola_y_conserva_el_acuse(self):
        with patch.object(Path, "open", side_effect=PermissionError), \
                self.assertLogs("webhook_log", level="WARNING") as consola:
            self.assertEqual(await self.post("/webhook-cep", CEP), (200, {"mensaje": "recibido"}))
        self.http.assert_called_once()
        self.assertIn("resultado", consola.output[-1])
        self.assertNotIn("PRIVADO", "".join(consola.output))
