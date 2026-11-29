"""Tests del contrato OpenAPI formal (RNF-03) y del manejo estándar de errores RFC 9457."""
from pathlib import Path

import yaml

from app.main import app

OPENAPI_PATH = Path(__file__).resolve().parent.parent / "docs" / "openapi.yml"


def test_archivo_openapi_existe_y_esta_sincronizado():
    assert OPENAPI_PATH.exists(), "Falta generar docs/openapi.yml con scripts/exportar_openapi.py"
    spec_archivo = yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))
    spec_app = app.openapi()
    assert spec_archivo == spec_app


def test_contrato_openapi_tiene_seguridad_y_esquema_problema():
    spec = app.openapi()
    assert spec["openapi"] == "3.0.3"

    components = spec["components"]
    assert "Problema" in components["schemas"]
    assert "oauth2" in components["securitySchemes"]
    assert "bearerAuth" in components["securitySchemes"]
    assert "XRequestId" in components["parameters"]
    assert "XRequestId" in components["headers"]

    for nombre_resp in (
        "SolicitudInvalida",
        "NoAutenticado",
        "SinPermiso",
        "NoEncontrado",
        "Conflicto",
        "NoProcesable",
        "ErrorInterno",
        "ServicioNoDisponible",
    ):
        resp = components["responses"][nombre_resp]
        assert "application/problem+json" in resp["content"]
        assert resp["content"]["application/problem+json"]["schema"] == {
            "$ref": "#/components/schemas/Problema"
        }

    # Verificar que los endpoints protegidos declaran scopes y /health es público
    assert spec["paths"]["/health"]["get"]["security"] == []
    assert {"oauth2": ["tarifas:read"]} in spec["paths"]["/tarifas/estimar"]["post"]["security"]
    assert {"oauth2": ["pagos:write"]} in spec["paths"]["/pagos/autorizar"]["post"]["security"]
    assert {"oauth2": ["liquidaciones:write"]} in spec["paths"]["/liquidaciones"]["post"]["security"]


def test_errores_cumplen_rfc_9457_y_propagan_x_request_id(client):
    req_id = "req-prueba-m7.01"
    res = client.get("/pagos/viaje-inexistente", headers={"X-Request-Id": req_id})

    assert res.status_code == 404
    assert res.headers["content-type"].startswith("application/problem+json")
    assert res.headers["X-Request-Id"] == req_id

    cuerpo = res.json()
    assert cuerpo["type"] == "about:blank"
    assert cuerpo["title"] == "No encontrado"
    assert cuerpo["status"] == 404
    assert cuerpo["detail"] == "M7_PAGO_NO_ENCONTRADO"
    assert cuerpo["instance"] == "/pagos/viaje-inexistente"


def test_x_request_id_invalido_se_reemplaza_sin_error(client):
    res = client.get("/health", headers={"X-Request-Id": "invalido con espacios!!!"})
    assert res.status_code == 200
    assert "X-Request-Id" in res.headers
    assert res.headers["X-Request-Id"] != "invalido con espacios!!!"


def test_error_validacion_pydantic_devuelve_rfc_9457_422(client):
    res = client.post("/tarifas/estimar", json={"tipo_vehiculo": "auto"})
    assert res.status_code == 422
    assert res.headers["content-type"].startswith("application/problem+json")
    cuerpo = res.json()
    assert cuerpo["type"] == "/errores/no-procesable"
    assert cuerpo["title"] == "Entidad no procesable"
    assert cuerpo["status"] == 422
    assert isinstance(cuerpo["detail"], list)
    assert cuerpo["instance"] == "/tarifas/estimar"
