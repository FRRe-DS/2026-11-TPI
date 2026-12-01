"""
Módulo de Seguridad y Autenticación con Keycloak (RNF-12).
Valida tokens JWT Bearer emitidos por Keycloak (realm ds-2026-realm)
y comprueba la autorización basada en Scopes OAuth2 según docs/openapi.yml.
"""
import hmac
import logging
from typing import Any, Callable, Dict, List, Optional, Set

import jwt
from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import settings

logger = logging.getLogger("m7.seguridad")

# Esquema de autenticación Bearer para FastAPI / OpenAPI docs
oauth2_scheme = HTTPBearer(auto_error=False)

# Cliente JWKS en memoria (Keycloak certs cache)
_jwks_client: Optional[jwt.PyJWKClient] = None
_custom_key_resolver: Optional[Callable[[str], Any]] = None


def get_jwks_client() -> jwt.PyJWKClient:
    """Devuelve o inicializa la instancia singleton del cliente JWKS con caché."""
    global _jwks_client
    if _jwks_client is None:
        _jwks_client = jwt.PyJWKClient(
            settings.KEYCLOAK_CERTS_URL,
            cache_jwk_set=True,
            lifespan=3600,
        )
    return _jwks_client


def set_custom_key_resolver(resolver: Optional[Callable[[str], Any]]) -> None:
    """Permite inyectar un resolver de claves personalizado (útil para tests unitarios)."""
    global _custom_key_resolver
    _custom_key_resolver = resolver


def resolver_clave_firma(token: str) -> Any:
    """Obtiene la clave de firma pública para validar el token JWT."""
    if _custom_key_resolver is not None:
        return _custom_key_resolver(token)

    try:
        client = get_jwks_client()
        signing_key = client.get_signing_key_from_jwt(token)
        return signing_key.key
    except Exception as exc:
        logger.warning("Fallo al obtener la clave JWKS desde Keycloak: %s", exc)
        raise StarletteHTTPException(
            status_code=401,
            detail="No fue posible verificar la firma del token con el servidor de autenticación.",
            headers={"WWW-Authenticate": 'Bearer error="invalid_token", error_description="Key verification failed"'},
        )


def extraer_alcances(payload: Dict[str, Any]) -> Set[str]:
    """Extrae todos los scopes y roles del payload JWT para autorización unificada."""
    alcances: Set[str] = set()

    # 1. Claim estándar de OAuth2: 'scope' (cadena separada por espacios o lista)
    scope_claim = payload.get("scope")
    if isinstance(scope_claim, str):
        alcances.update(s.strip() for s in scope_claim.split() if s.strip())
    elif isinstance(scope_claim, (list, tuple)):
        alcances.update(str(s).strip() for s in scope_claim if s)

    # 2. Roles de Keycloak a nivel realm ('realm_access.roles') y claim plano ('roles' de m7-token)
    realm_roles = payload.get("realm_access", {}).get("roles", [])
    if isinstance(realm_roles, (list, tuple)):
        alcances.update(str(r).strip() for r in realm_roles if r)

    top_roles = payload.get("roles", [])
    if isinstance(top_roles, (list, tuple)):
        alcances.update(str(r).strip() for r in top_roles if r)

    # 3. Roles de clientes Keycloak ('resource_access.*.roles')
    resource_access = payload.get("resource_access", {})
    if isinstance(resource_access, dict):
        for client_data in resource_access.values():
            if isinstance(client_data, dict):
                client_roles = client_data.get("roles", [])
                if isinstance(client_roles, (list, tuple)):
                    alcances.update(str(r).strip() for r in client_roles if r)

    return alcances


def obtener_emisores_validos() -> List[str]:
    """Construye la lista de emisores (iss) aceptados (soporta host local y red Docker)."""
    emisores: List[str] = []
    for raw in (settings.KEYCLOAK_ISSUER, getattr(settings, "KEYCLOAK_ISSUER_URI", "")):
        if raw:
            for item in raw.split(","):
                limpio = item.strip().rstrip("/")
                if limpio and limpio not in emisores:
                    emisores.append(limpio)
    return emisores


def decodificar_token(token: str) -> Dict[str, Any]:
    """Decodifica y valida la firma, expiración y claims de un token JWT."""
    clave = resolver_clave_firma(token)
    emisores_validos = obtener_emisores_validos()

    opciones = {
        "verify_signature": True,
        "verify_exp": True,
        "verify_nbf": True,
        "verify_iat": True,
        "verify_aud": bool(settings.KEYCLOAK_AUDIENCE),
        "verify_iss": bool(emisores_validos),
    }

    kwargs: Dict[str, Any] = {
        "algorithms": [settings.KEYCLOAK_ALGORITHM],
        "options": opciones,
    }
    if settings.KEYCLOAK_AUDIENCE:
        kwargs["audience"] = settings.KEYCLOAK_AUDIENCE
    if emisores_validos:
        kwargs["issuer"] = emisores_validos

    try:
        payload = jwt.decode(token, clave, **kwargs)
        return payload
    except jwt.ExpiredSignatureError:
        raise StarletteHTTPException(
            status_code=401,
            detail="El token JWT ha expirado.",
            headers={"WWW-Authenticate": 'Bearer error="invalid_token", error_description="The token has expired"'},
        )
    except jwt.InvalidIssuerError:
        raise StarletteHTTPException(
            status_code=401,
            detail="Emisor (iss) del token inválido.",
            headers={"WWW-Authenticate": 'Bearer error="invalid_token", error_description="Invalid issuer"'},
        )
    except jwt.InvalidAudienceError:
        raise StarletteHTTPException(
            status_code=401,
            detail="Audiencia (aud) del token inválida.",
            headers={"WWW-Authenticate": 'Bearer error="invalid_token", error_description="Invalid audience"'},
        )
    except jwt.PyJWTError as exc:
        raise StarletteHTTPException(
            status_code=401,
            detail=f"Token JWT inválido o malformado: {str(exc)}",
            headers={"WWW-Authenticate": 'Bearer error="invalid_token", error_description="Malformed or invalid token"'},
        )


async def obtener_usuario_actual(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(oauth2_scheme),
) -> Dict[str, Any]:
    """
    Dependencia de FastAPI para autenticar la petición.
    Si AUTH_DISABLED=true y no se envían credenciales, permite el acceso con rol de desarrollo.
    Si se envían credenciales o AUTH_DISABLED=false, valida estrictamente el JWT.
    """
    if credentials is None:
        if settings.AUTH_DISABLED:
            # Modo desarrollo / bypass para pruebas sin Keycloak
            return {
                "sub": "anonymous-dev",
                "username": "developer",
                "email": "dev@local",
                "scopes": [
                    "tarifas:read",
                    "tarifas:write",
                    "pagos:read",
                    "pagos:write",
                    "liquidaciones:read",
                    "liquidaciones:write",
                ],
                "payload": {},
            }
        raise StarletteHTTPException(
            status_code=401,
            detail="Falta el encabezado de autorización Bearer.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if credentials.scheme.lower() != "bearer":
        raise StarletteHTTPException(
            status_code=401,
            detail="El esquema de autenticación debe ser Bearer.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = decodificar_token(credentials.credentials)
    alcances = extraer_alcances(payload)

    return {
        "sub": payload.get("sub", ""),
        "username": payload.get("preferred_username") or payload.get("sub", ""),
        "email": payload.get("email"),
        "scopes": list(alcances),
        "payload": payload,
    }


ROLES_ADMINISTRATIVOS_O_SERVICIO = frozenset(
    {
        "OPERADOR",
        "ADMIN",
        "SERVICIO",
        "TARIFAS-BE",
        "VIAJES-BE",
        "RESERVAS-BE",
    }
)


def requerir_alcance(
    alcance_requerido: str,
    solo_operador_o_servicio: bool = False,
) -> Callable[..., Any]:
    """
    Fábrica de dependencias para autorización RBAC / Scopes.
    Exige que el usuario autenticado cuente con `alcance_requerido` en sus permisos.
    Si `solo_operador_o_servicio=True`, bloquea con 403 a tokens de persona
    (`CLIENTE` o `CONDUCTOR`) que no tengan rol `OPERADOR`/`ADMIN`/`SERVICIO`.
    """

    async def dependencia_alcance(
        usuario: Dict[str, Any] = Depends(obtener_usuario_actual),
    ) -> Dict[str, Any]:
        # En modo AUTH_DISABLED con usuario dev simulado, permitir
        if settings.AUTH_DISABLED and usuario.get("sub") == "anonymous-dev":
            return usuario

        scopes_usuario = set(usuario.get("scopes", []))
        if alcance_requerido not in scopes_usuario:
            raise StarletteHTTPException(
                status_code=403,
                detail=f"Permisos insuficientes. Se requiere el alcance '{alcance_requerido}'.",
                headers={
                    "WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{alcance_requerido}"'
                },
            )

        if solo_operador_o_servicio:
            roles = _extraer_roles_usuario(usuario)
            es_persona = "CLIENTE" in roles or "CONDUCTOR" in roles
            es_autorizado = bool(roles & ROLES_ADMINISTRATIVOS_O_SERVICIO)
            if es_persona and not es_autorizado:
                raise StarletteHTTPException(
                    status_code=403,
                    detail="Permisos insuficientes. Esta operación requiere rol OPERADOR o cuenta de servicio.",
                )

        return usuario

    return dependencia_alcance


def validar_webhook_secret(
    x_webhook_secret: Optional[str] = Header(default=None, alias="X-Webhook-Secret"),
) -> str:
    """
    Valida el secreto compartido de la pasarela en `X-Webhook-Secret` (RNF-06).
    Responde 401 si falta, no está configurado o no coincide.
    """
    secreto_esperado = settings.WEBHOOK_PASARELA_SECRET
    if not secreto_esperado or not x_webhook_secret:
        raise StarletteHTTPException(
            status_code=401,
            detail="Falta el secreto de webhook o no es válido.",
        )
    if not hmac.compare_digest(x_webhook_secret, secreto_esperado):
        raise StarletteHTTPException(
            status_code=401,
            detail="El secreto de webhook no es válido.",
        )
    return x_webhook_secret


def _extraer_roles_usuario(usuario: Dict[str, Any]) -> Set[str]:
    """Obtiene los roles normalizados en mayúsculas desde el payload JWT (incluyendo `roles` de m7-token)."""
    roles: Set[str] = set()
    payload = usuario.get("payload") or {}
    if isinstance(payload, dict):
        for r in payload.get("realm_access", {}).get("roles", []) or []:
            if r:
                roles.add(str(r).strip().upper())
        top_roles = payload.get("roles")
        if isinstance(top_roles, (list, tuple)):
            for r in top_roles:
                if r:
                    roles.add(str(r).strip().upper())
        single_role = payload.get("role")
        if isinstance(single_role, str) and single_role.strip():
            roles.add(single_role.strip().upper())
        for client_data in (payload.get("resource_access") or {}).values():
            if isinstance(client_data, dict):
                for r in client_data.get("roles", []) or []:
                    if r:
                        roles.add(str(r).strip().upper())
    for s in usuario.get("scopes", []):
        if s:
            roles.add(str(s).strip().upper())
    return roles


def es_rol_restringido(usuario: Dict[str, Any], rol_objetivo: str) -> bool:
    """
    Indica si el usuario posee el rol de persona (`CLIENTE` o `CONDUCTOR`)
    y no tiene un rol administrativo (`OPERADOR` / `ADMIN` / `SERVICIO`).
    """
    if settings.AUTH_DISABLED and usuario.get("sub") == "anonymous-dev":
        return False
    roles = _extraer_roles_usuario(usuario)
    if roles & ROLES_ADMINISTRATIVOS_O_SERVICIO:
        return False
    return rol_objetivo.strip().upper() in roles


def verificar_dueno_recurso(
    usuario: Dict[str, Any],
    dueno_id: Optional[str],
    rol_objetivo: str,
) -> None:
    """
    Controla propiedad del recurso según RF-1.3 cuando AUTH_DISABLED=false:
    - CLIENTE solo ve sus propios pagos (`sub == cliente_id`).
    - CONDUCTOR solo ve sus propias liquidaciones/saldo (`sub == beneficiario_id`).
    Si no coincide, responde 403 Sin permiso.
    """
    if settings.AUTH_DISABLED:
        return
    if not es_rol_restringido(usuario, rol_objetivo):
        return
    sub = str(usuario.get("sub") or "")
    if not dueno_id or not sub or sub != str(dueno_id):
        raise StarletteHTTPException(
            status_code=403,
            detail="No tiene permiso para acceder a recursos de otro usuario.",
        )
