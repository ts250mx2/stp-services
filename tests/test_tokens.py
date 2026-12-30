import os
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import HTTPException

import main


class TokenFileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(main, "TOKEN_DIR", folder))
        stack.enter_context(patch.dict(os.environ))
        os.environ.pop("PAGO_BEARER_TOKEN", None)
        os.environ.pop("WEBHOOK_BEARER_TOKEN", None)
        self.pago = folder / "pago.token"
        self.webhook = folder / "webhook.token"
        self.pago.write_text("orden-local\n", encoding="utf-8")
        self.webhook.write_text("aviso-local\n", encoding="utf-8")

    def headers(self, variable):
        return main._headers_pago(variable, "https://pagos.test/api")

    async def test_lee_los_dos_archivos_al_iniciar_y_actualiza_al_reiniciar(self):
        async with main.app.router.lifespan_context(main.app):
            self.webhook.write_text("aviso-nuevo", encoding="utf-8")
            self.assertEqual(self.headers("PAGO_BEARER_TOKEN"), {"Authorization": "Bearer orden-local"})
            self.assertEqual(self.headers("WEBHOOK_BEARER_TOKEN"), {"Authorization": "Bearer aviso-local"})
        async with main.app.router.lifespan_context(main.app):
            self.assertEqual(self.headers("WEBHOOK_BEARER_TOKEN"), {"Authorization": "Bearer aviso-nuevo"})

    async def test_variable_de_entorno_tiene_prioridad_solo_para_su_servicio(self):
        os.environ["WEBHOOK_BEARER_TOKEN"] = "aviso-entorno"
        async with main.app.router.lifespan_context(main.app):
            self.assertEqual(self.headers("WEBHOOK_BEARER_TOKEN"), {"Authorization": "Bearer aviso-entorno"})
            self.assertEqual(self.headers("PAGO_BEARER_TOKEN"), {"Authorization": "Bearer orden-local"})

    async def test_archivo_ausente_o_invalido_no_expone_el_token_ni_bloquea_ordenes(self):
        self.webhook.unlink()
        for contenido in (None, b"", b"\xff", b"Bearer PRIVADO", b"PRIVADO\nX-Test: 1"):
            with self.subTest(contenido=contenido):
                if contenido is not None:
                    self.webhook.write_bytes(contenido)
                async with main.app.router.lifespan_context(main.app):
                    with self.assertRaises(HTTPException) as error:
                        self.headers("WEBHOOK_BEARER_TOKEN")
                    self.assertEqual(error.exception.status_code, 503)
                    self.assertNotIn("PRIVADO", error.exception.detail)
                    self.assertEqual(self.headers("PAGO_BEARER_TOKEN"), {"Authorization": "Bearer orden-local"})
