"""
Pruebas automatizadas de Seguridad (RNF-12):
- Autenticación con JWT Bearer emitidos por Keycloak (realm ds-2026-realm).
- Autorización basada en Scopes OAuth2 (tarifas:read, pagos:write, etc.).
- Respuestas de error estandarizadas según RFC 9457 (401 NoAutenticado, 403 SinPermiso).
- Endpoint /health público sin necesidad de credenciales.
"""
import time
from typing import Any, Dict, List, Optional
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.config import settings
from app.core.security import set_custom_key_resolver

# Generar un par de claves RSA en memoria para firmar y validar tokens de prueba
_PRIVATE_KEY = rsa.generate_private_key(
    public_exponent=65537,
    key_size=2048,
)
_PUBLIC_KEY = _PRIVATE_KEY.public_key()


def _resolver_clave_test(token: str) -> Any:
    return _PUBLIC_KEY


def _crear_token_jwt(
    scopes: Optional[List[str]] = None,
    roles: Optional[List[str]] = None,
    expira_en_segundos: int = 300,
    issuer: Optional[str] = None,
    audience: Optional[str] = None,
    sub: str = "usuario-test-123",
) -> str:
    """Helper para forjar tokens JWT de prueba firmados con la clave privada de test."""
    ahora = int(time.time())
    payload: Dict[str, Any] = {
        "sub": sub,
        "preferred_username": "test_user",
        "email": "test@m7.local",
        "iat": ahora,
        "nbf": ahora,
        "exp": ahora + expira_en_segundos,
        "iss": issuer or settings.KEYCLOAK_ISSUER,
    }
    if audience:
        payload["aud"] = audience
    if scopes is not None:
        payload["scope"] = " ".join(scopes)
    if roles is not None:
        payload["realm_access"] = {"roles": roles}

    return jwt.encode(payload, _PRIVATE_KEY, algorithm="RS256")


@pytest.fixture(autouse=True)
def setup_seguridad_mock():
    """Configura el resolver de claves de test y restaura al terminar."""
    set_custom_key_resolver(_resolver_clave_test)
    yield
    set_custom_key_resolver(None)


def test_sin_token_retorna_401_cuando_auth_habilitada(client):
    """Una petición sin token a un endpoint protegido debe devolver HTTP 401 RFC 9457."""
    prev_auth = settings.AUTH_DISABLED
    try:
        settings.AUTH_DISABLED = False
        resp = client.get("/tarifas/parametros")
        assert resp.status_code == 401
        assert resp.headers.get("content-type") == "application/problem+json"
        assert resp.headers.get("X-Request-Id") is not None
        assert resp.headers.get("X-Correlation-ID") is not None

        cuerpo = resp.json()
        assert cuerpo["status"] == 401
        assert cuerpo["title"] == "No autenticado"
        assert "Bearer" in resp.headers.get("WWW-Authenticate", "")
    finally:
        settings.AUTH_DISABLED = prev_auth


def test_token_malformado_retorna_401(client):
    """Un token corrupto o malformado debe ser rechazado con 401."""
    prev_auth = settings.AUTH_DISABLED
    try:
        settings.AUTH_DISABLED = False
        resp = client.get(
            "/tarifas/parametros",
            headers={"Authorization": "Bearer token_completamente_invalido.123"},
        )
        assert resp.status_code == 401
        cuerpo = resp.json()
        assert cuerpo["status"] == 401
        assert cuerpo["title"] == "No autenticado"
    finally:
        settings.AUTH_DISABLED = prev_auth


def test_token_expirado_retorna_401(client):
    """Un token con tiempo de vida expirado debe ser rechazado con 401."""
    prev_auth = settings.AUTH_DISABLED
    try:
        settings.AUTH_DISABLED = False
        token_expirado = _crear_token_jwt(
            scopes=["tarifas:read"],
            expira_en_segundos=-60,
        )
        resp = client.get(
            "/tarifas/parametros",
            headers={"Authorization": f"Bearer {token_expirado}"},
        )
        assert resp.status_code == 401
        cuerpo = resp.json()
        assert cuerpo["status"] == 401
        assert "expirado" in cuerpo.get("detail", "").lower()
    finally:
        settings.AUTH_DISABLED = prev_auth


def test_token_sin_scope_requerido_retorna_403(client):
    """Un token válido pero sin el scope requerido debe ser rechazado con 403 SinPermiso."""
    prev_auth = settings.AUTH_DISABLED
    try:
        settings.AUTH_DISABLED = False
        # Token con scope de pagos pero llama a tarifas
        token_pagos = _crear_token_jwt(scopes=["pagos:read", "pagos:write"])
        resp = client.get(
            "/tarifas/parametros",
            headers={"Authorization": f"Bearer {token_pagos}"},
        )
        assert resp.status_code == 403
        assert resp.headers.get("content-type") == "application/problem+json"

        cuerpo = resp.json()
        assert cuerpo["status"] == 403
        assert cuerpo["title"] == "Sin permiso"
        assert "tarifas:read" in cuerpo.get("detail", "")
        assert "insufficient_scope" in resp.headers.get("WWW-Authenticate", "")
    finally:
        settings.AUTH_DISABLED = prev_auth


def test_token_con_scope_correcto_retorna_200(client):
    """Un token con el scope tarifas:read debe permitir consultar parámetros tarifarios (200 OK)."""
    prev_auth = settings.AUTH_DISABLED
    try:
        settings.AUTH_DISABLED = False
        token_valido = _crear_token_jwt(scopes=["tarifas:read"])
        resp = client.get(
            "/tarifas/parametros",
            headers={"Authorization": f"Bearer {token_valido}"},
        )
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)
        assert len(resp.json()) >= 1
    finally:
        settings.AUTH_DISABLED = prev_auth


def test_token_con_roles_realm_fallback_retorna_200(client):
    """Comprueba que si Keycloak envía el rol en realm_access.roles, se autoriza correctamente."""
    prev_auth = settings.AUTH_DISABLED
    try:
        settings.AUTH_DISABLED = False
        token_roles = _crear_token_jwt(roles=["tarifas:read"])
        resp = client.get(
            "/tarifas/parametros",
            headers={"Authorization": f"Bearer {token_roles}"},
        )
        assert resp.status_code == 200
    finally:
        settings.AUTH_DISABLED = prev_auth


def test_endpoint_health_es_publico_sin_token(client):
    """El endpoint /health debe ser accesible públicamente sin token alguno según OpenAPI (security: [])."""
    prev_auth = settings.AUTH_DISABLED
    try:
        settings.AUTH_DISABLED = False
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
    finally:
        settings.AUTH_DISABLED = prev_auth


def test_autorizar_pago_requiere_scope_pagos_write(client):
    """Comprueba que /pagos/autorizar exige pagos:write y rechaza pagos:read."""
    prev_auth = settings.AUTH_DISABLED
    try:
        settings.AUTH_DISABLED = False
        token_solo_read = _crear_token_jwt(scopes=["pagos:read"])
        payload_pago = {
            "viaje_id": "viaje-sec-1",
            "cliente_id": "cli-sec-1",
            "medio_pago_id": "mp-sec-1",
            "monto_estimado": 1500.0,
            "idempotency_key": "idem-sec-test-1",
        }
        # Con pagos:read debe dar 403
        resp_403 = client.post(
            "/pagos/autorizar",
            json=payload_pago,
            headers={"Authorization": f"Bearer {token_solo_read}"},
        )
        assert resp_403.status_code == 403
        assert resp_403.json()["title"] == "Sin permiso"

        # Con pagos:write pasa la barrera de seguridad
        token_write = _crear_token_jwt(scopes=["pagos:write"])
        resp_write = client.post(
            "/pagos/autorizar",
            json=payload_pago,
            headers={"Authorization": f"Bearer {token_write}"},
        )
        # Pasa la seguridad (puede ser 200 o fallo funcional de medio de pago inexistente, pero NO 401 ni 403)
        assert resp_write.status_code not in (401, 403)
    finally:
        settings.AUTH_DISABLED = prev_auth


def test_liquidaciones_requiere_scope_liquidaciones_write(client):
    """Comprueba que /liquidaciones exige liquidaciones:write y rechaza liquidaciones:read."""
    prev_auth = settings.AUTH_DISABLED
    prev_rmq = settings.RABBITMQ_ENABLED
    try:
        settings.AUTH_DISABLED = False
        settings.RABBITMQ_ENABLED = False
        token_solo_read = _crear_token_jwt(scopes=["liquidaciones:read"])
        payload_liq = {
            "conductor_id": "cond-sec-1",
            "desde": "2026-11-01 00:00:00",
            "hasta": "2026-11-07 23:59:59",
            "cantidad_viajes": 10,
            "bruto": 50000.0,
            "comision": 7500.0,
            "neto": 42500.0,
            "idempotency_key": "idem-liq-sec-1",
        }
        # Con liquidaciones:read debe dar 403
        resp_403 = client.post(
            "/liquidaciones",
            json=payload_liq,
            headers={"Authorization": f"Bearer {token_solo_read}"},
        )
        assert resp_403.status_code == 403
        assert resp_403.json()["title"] == "Sin permiso"

        # Con liquidaciones:write se procesa
        token_write = _crear_token_jwt(scopes=["liquidaciones:write"])
        resp_write = client.post(
            "/liquidaciones",
            json=payload_liq,
            headers={"Authorization": f"Bearer {token_write}"},
        )
        assert resp_write.status_code == 200
        assert resp_write.json()["liquidacion"]["estado"] in ("pendiente", "generada")
    finally:
        settings.AUTH_DISABLED = prev_auth
        settings.RABBITMQ_ENABLED = prev_rmq


def test_auth_disabled_permite_acceso_transparente(client):
    """Cuando AUTH_DISABLED=True, las peticiones sin token son permitidas (modo dev)."""
    prev_auth = settings.AUTH_DISABLED
    try:
        settings.AUTH_DISABLED = True
        resp = client.get("/tarifas/parametros")
        assert resp.status_code == 200
    finally:
        settings.AUTH_DISABLED = prev_auth


def test_multiples_emisores_docker_y_localhost_aceptados(client):
    """En Docker Compose se aceptan tokens emitidos desde localhost:8080 (Swagger) y keycloak:8080 (red interna)."""
    prev_auth = settings.AUTH_DISABLED
    prev_iss = settings.KEYCLOAK_ISSUER
    try:
        settings.AUTH_DISABLED = False
        settings.KEYCLOAK_ISSUER = (
            "http://localhost:8080/realms/ds-2026-realm,"
            "http://keycloak:8080/realms/ds-2026-realm"
        )
        for emisor in (
            "http://localhost:8080/realms/ds-2026-realm",
            "http://keycloak:8080/realms/ds-2026-realm",
        ):
            token = _crear_token_jwt(scopes=["tarifas:read"], issuer=emisor)
            resp = client.get(
                "/tarifas/parametros",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 200

        token_otro = _crear_token_jwt(
            scopes=["tarifas:read"],
            issuer="http://otro-servidor:8080/realms/otro",
        )
        resp_401 = client.get(
            "/tarifas/parametros",
            headers={"Authorization": f"Bearer {token_otro}"},
        )
        assert resp_401.status_code == 401
    finally:
        settings.AUTH_DISABLED = prev_auth
        settings.KEYCLOAK_ISSUER = prev_iss
