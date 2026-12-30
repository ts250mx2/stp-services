from getpass import getpass

import requests

url = "http://127.0.0.1:8000/crear-orden-stp"

payload = {
    "nombre_beneficiario": "PruebEuropiel",
    "cuenta_beneficiario": "Prueba REST",
    "rfc_curp_beneficiario": "646180688500000002",
    "id_sucursal": 1,
    "id_bloque": 1
}

if __name__ == "__main__":
    token = getpass("PAGO_BEARER_TOKEN sin prefijo Bearer (solo entorno de pruebas): ").strip()
    if not token:
        raise SystemExit("Falta el token. No se envió la solicitud.")
    response = requests.post(
        url, json=payload, headers={"Authorization": f"Bearer {token}"}, allow_redirects=False, timeout=30,
    )
    print(f"Status Code: {response.status_code}")
    print(f"Response Body: {response.text}")
