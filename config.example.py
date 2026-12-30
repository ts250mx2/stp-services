"""Copia este archivo como config.py y configura los valores del entorno."""

import os


PAGO_BASE_URL = "https://pagos.example.invalid/api/Pago"
WEBHOOK_STP_URL = f"{PAGO_BASE_URL}/WebhookSTP"
WEBHOOK_CEP_URL = f"{PAGO_BASE_URL}/WebhookCEP"
CREAR_ORDEN_STP_DB_URL = f"{PAGO_BASE_URL}/CrearOrdenSTPDB"
ACTUALIZAR_ORDEN_STP_DB_URL = f"{PAGO_BASE_URL}/ActualizarOrdenSTPDB"
REGISTRAR_INTENTO_STP_URL = f"{PAGO_BASE_URL}/RegistrarIntentoSTP"

STP_WEBSERVICE_URL = "https://stp.example.invalid/speiws/rest/ordenPago/registra"
STP_EMPRESA = ""
STP_INSTITUCION_OPERANTE = ""
STP_INSTITUCION_CONTRAPARTE = ""
STP_CUENTA_ORDENANTE = ""
STP_NOMBRE_ORDENANTE = ""
STP_RFC_CURP_ORDENANTE = ""
STP_TIPO_CUENTA_ORDENANTE = "40"
STP_TIPO_CUENTA_BENEFICIARIO = "40"
STP_TIPO_PAGO = "1"
STP_CONCEPTO_PAGO = "Prueba"
STP_MONTO = "0.01"

STP_CERT_PATH = os.getenv("STP_CERT_PATH", "")
STP_CERT_PASSWORD = os.getenv("STP_CERT_PASSWORD", "")
