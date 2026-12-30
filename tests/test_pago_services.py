import json
import os
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException

import main


class PagoServicesTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.authorization = []
        self.replies = []
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(
            os.environ,
            PAGO_BEARER_TOKEN="token-local-de-prueba",
            WEBHOOK_BEARER_TOKEN="token-webhook-de-prueba",
        ))
        stack.enter_context(patch.object(requests.adapters.HTTPAdapter, "send", self.respond))
        stack.enter_context(patch("builtins.print"))
        cert_path = Path(stack.enter_context(TemporaryDirectory())) / "test.pem"
        stack.enter_context(patch.object(main, "TOKEN_DIR", cert_path.parent))
        stack.enter_context(patch.object(main.webhook_log, "LOG_DIR", cert_path.parent / "logs"))
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cert_path.write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ))
        stack.enter_context(patch.multiple(main.config, STP_CERT_PATH=str(cert_path), STP_CERT_PASSWORD=""))
        self.order = main.CreateOrderRequest(
            nombreBeneficiario="Beneficiario de prueba",
            cuentaBeneficiario="000000000000000001",
            rfcCurpBeneficiario="RFC-DE-PRUEBA",
            referenciaNumerica="12345",
            id_sucursal=3,
            id_bloque=7,
            institucionContraparte="40000",
        )

    def respond(self, request, **kwargs):
        self.sent.append((request.method, request.url, json.loads(request.body)))
        self.authorization.append(request.headers.get("Authorization"))
        self.assertTrue(self.replies, "Solicitud HTTP inesperada")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, body, *headers = reply
        response = requests.Response()
        response.status_code = status
        if headers:
            response.headers.update(headers[0])
        response.request = request
        response.url = request.url
        response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return response

    def invoke(self, path, payload):
        route = next(r for r in main.app.routes if r.path == path and "POST" in r.methods)
        return route.endpoint(payload)

    def test_crear_y_actualizar_en_orden(self):
        for key in ("claveRastreo", "clave_rastreo"):
            with self.subTest(key=key):
                self.sent.clear()
                self.authorization.clear()
                self.replies = [(200, {key: "RASTREO-1"}), (200, {"resultado": {"id": 42}}), (204, None)]
                result = self.invoke("/crear-orden-stp", self.order)
                self.assertEqual(result.model_dump(), {"clave_rastreo": "RASTREO-1", "id_orden_stp": 42})

                self.assertEqual([(method, url) for method, url, _ in self.sent], [
                    ("POST", main.config.CREAR_ORDEN_STP_DB_URL),
                    ("PUT", main.config.STP_WEBSERVICE_URL),
                    ("POST", main.config.ACTUALIZAR_ORDEN_STP_DB_URL),
                ])
                self.assertTrue(self.sent[0][1].startswith("https://"))
                self.assertTrue(self.sent[2][1].startswith("https://"))
                bearer = "Bearer token-local-de-prueba"
                self.assertEqual(self.authorization, [bearer, None, bearer])
                expected_fields = (
                    "nombreBeneficiario", "cuentaBeneficiario", "tipoCuentaBeneficiario",
                    "rfcCurpBeneficiario", "institucionContraparte", "nombreOrdenante",
                    "cuentaOrdenante", "tipoCuentaOrdenante", "rfcCurpOrdenante",
                    "institucionOperante", "empresa", "conceptoPago", "monto", "tipoPago",
                    "id_sucursal", "id_bloque",
                )
                order = main.PaymentOrder(**self.order.model_dump())
                self.assertEqual(self.sent[0][2], {key: getattr(order, key) for key in expected_fields})
                self.assertEqual(self.sent[1][2]["claveRastreo"], "RASTREO-1")
                self.assertEqual(self.sent[1][2]["referenciaNumerica"], self.order.referenciaNumerica)
                self.assertTrue(self.sent[1][2]["firma"])
                self.assertEqual(self.sent[2][2], {"clave_rastreo": "RASTREO-1", "id_orden_stp": 42})

    def test_token_ausente_o_invalido_impide_cualquier_llamada(self):
        for token in (None, "", "   ", "Bearer token-local", "prueba\r\nX-Test: valor"):
            with self.subTest(token=token), patch.dict(os.environ):
                if token is None:
                    os.environ.pop("PAGO_BEARER_TOKEN")
                else:
                    os.environ["PAGO_BEARER_TOKEN"] = token
                with self.assertRaises(HTTPException) as error:
                    self.invoke("/crear-orden-stp", self.order)
                self.assertEqual(error.exception.status_code, 503)
                self.assertEqual(self.sent, [])

    def test_http_en_creacion_o_actualizacion_detiene_el_flujo_antes_de_crear(self):
        for setting in ("CREAR_ORDEN_STP_DB_URL", "ACTUALIZAR_ORDEN_STP_DB_URL"):
            with self.subTest(setting=setting), patch.object(main.config, setting, "http://pagos.test/api"):
                with self.assertRaises(HTTPException) as error:
                    self.invoke("/crear-orden-stp", self.order)
                self.assertEqual(error.exception.status_code, 503)
                self.assertEqual(self.sent, [])

    def test_creacion_no_autorizada_no_envia_pago_a_stp(self):
        self.replies = [(401, {"claveRastreo": "RASTREO-IGNORADO"})]
        with self.assertRaises(HTTPException) as error:
            self.invoke("/crear-orden-stp", self.order)
        self.assertEqual(error.exception.status_code, 502)
        self.assertEqual([url for _, url, _ in self.sent], [main.config.CREAR_ORDEN_STP_DB_URL])
        self.assertEqual(self.authorization, ["Bearer token-local-de-prueba"])

    def test_no_reenvia_el_token_en_una_redireccion(self):
        self.replies = [(307, b"", {"Location": "https://otro.test/orden"})]
        with self.assertRaises(HTTPException) as error:
            self.invoke("/crear-orden-stp", self.order)
        self.assertEqual(error.exception.status_code, 502)
        self.assertEqual([url for _, url, _ in self.sent], [main.config.CREAR_ORDEN_STP_DB_URL])

    def test_creacion_fallida_detiene_el_pago(self):
        for reply in ((503, {}), (200, {}), (200, {"claveRastreo": ""}), (200, b"<html>"), requests.Timeout()):
            with self.subTest(reply=reply):
                self.sent.clear()
                self.replies = [reply]
                with self.assertRaises(HTTPException):
                    self.invoke("/crear-orden-stp", self.order)
                self.assertEqual([url for _, url, _ in self.sent], [main.config.CREAR_ORDEN_STP_DB_URL])

    def test_stp_sin_id_detiene_la_actualizacion(self):
        for body in ({"resultado": {}}, b"<html>"):
            with self.subTest(body=body):
                self.sent.clear()
                self.replies = [(201, {"claveRastreo": "RASTREO-2"}), (200, body)]
                with self.assertRaises(HTTPException):
                    self.invoke("/crear-orden-stp", self.order)
                self.assertEqual([url for _, url, _ in self.sent], [
                    main.config.CREAR_ORDEN_STP_DB_URL, main.config.STP_WEBSERVICE_URL,
                ])

    def test_actualizacion_fallida_devuelve_el_id_ya_registrado(self):
        self.replies = [(201, {"claveRastreo": "RASTREO-2"}), (200, {"resultado": {"id": 77}}), (500, {})]
        result = self.invoke("/crear-orden-stp", self.order)
        self.assertEqual(result.model_dump(), {"clave_rastreo": "RASTREO-2", "id_orden_stp": 77})
        self.assertEqual(len(self.sent), 3)

    def test_webhook_de_liquidacion_usa_su_propio_bearer(self):
        aviso = main.WebhookRequest(
            id=42, empresa="Prueba", claveRastreo="RASTREO-1",
            estado="Liquidado", tsLiquidacion="20260101123000",
        )
        self.replies = [(204, None)]
        self.assertEqual(self.invoke("/webhook", aviso), {"mensaje": "recibido"})
        self.assertEqual(self.sent[0][:2], ("POST", main.config.WEBHOOK_STP_URL))
        self.assertTrue(self.sent[0][1].startswith("https://"))
        self.assertEqual(self.authorization, ["Bearer token-webhook-de-prueba"])

    def test_cep_confirma_solo_si_el_servicio_acepta_los_ocho_campos(self):
        payload = {
            "rfcCep": "RFC-DE-PRUEBA", "urlCEP": "https://example.test/cep",
            "nombreCep": "Prueba", "empresa": "Prueba", "fechaOperacion": "20260101",
            "sello": "sello-prueba", "claveRastreo": "RASTREO-1",
            "cuentaBeneficiario": "000000000000000001",
        }
        cep = main.CEPRequest(**payload)
        self.replies = [(204, None), (400, {}), requests.Timeout()]
        self.assertEqual(self.invoke("/webhook-cep", cep), {"mensaje": "recibido"})
        for status in (502, 504):
            with self.assertRaises(HTTPException) as error:
                self.invoke("/webhook-cep", cep)
            self.assertEqual(error.exception.status_code, status)
        self.assertEqual(self.sent, [("POST", main.config.WEBHOOK_CEP_URL, payload)] * 3)
        self.assertTrue(self.sent[0][1].startswith("https://"))
        self.assertEqual(self.authorization, ["Bearer token-webhook-de-prueba"] * 3)


if __name__ == "__main__":
    unittest.main()
