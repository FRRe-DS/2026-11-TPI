import json
import logging
from typing import Any, Optional
import redis
from redis.exceptions import RedisError

from app.core.config import settings

logger = logging.getLogger("m7.redis")

_redis_client: Optional[redis.Redis] = None


def inicializar_redis() -> Optional[redis.Redis]:
    """Inicializa el pool de conexiones a Redis respetando la configuración.

    Si REDIS_ENABLED es False o falla la conexión, retorna None para degradación elegante.
    """
    global _redis_client
    if not settings.REDIS_ENABLED:
        logger.info("Redis está deshabilitado por configuración (REDIS_ENABLED=False).")
        _redis_client = None
        return None

    try:
        pool = redis.ConnectionPool(
            host=settings.REDIS_HOST,
            port=settings.REDIS_PORT,
            db=settings.REDIS_DB,
            password=settings.REDIS_PASSWORD if settings.REDIS_PASSWORD else None,
            decode_responses=True,
            socket_connect_timeout=2.0,
            socket_timeout=2.0,
            retry_on_timeout=True,
        )
        cliente = redis.Redis(connection_pool=pool)
        cliente.ping()
        _redis_client = cliente
        logger.info(
            "Conexión a Redis establecida con éxito (%s:%s db=%s).",
            settings.REDIS_HOST,
            settings.REDIS_PORT,
            settings.REDIS_DB,
        )
        return _redis_client
    except Exception as exc:
        logger.warning(
            "No se pudo conectar a Redis en %s:%s. Se activará degradación elegante a base de datos. Motivo: %s",
            settings.REDIS_HOST,
            settings.REDIS_PORT,
            exc,
        )
        _redis_client = None
        return None


def obtener_cliente_redis() -> Optional[redis.Redis]:
    """Retorna la instancia global del cliente Redis o intenta inicializarla si es None."""
    global _redis_client
    if _redis_client is None and settings.REDIS_ENABLED:
        return inicializar_redis()
    return _redis_client


def establecer_cliente_redis_para_tests(cliente: Optional[redis.Redis]) -> None:
    """Permite inyectar un cliente simulado (ej. fakeredis) durante la ejecución de pruebas."""
    global _redis_client
    _redis_client = cliente


def verificar_redis_salud() -> bool:
    """Verifica si Redis responde a un ping dentro del timeout. No arroja excepciones."""
    cliente = obtener_cliente_redis()
    if cliente is None:
        return False
    try:
        return bool(cliente.ping())
    except (RedisError, Exception) as exc:
        logger.debug("Fallo en healthcheck de Redis: %s", exc)
        return False


def obtener_json(clave: str) -> Optional[Any]:
    """Obtiene un valor almacenado en formato JSON desde Redis.

    Si la clave no existe, Redis está caído o el contenido es inválido, retorna None
    sin propagar excepciones (degradación elegante).
    """
    cliente = obtener_cliente_redis()
    if cliente is None:
        return None
    try:
        valor = cliente.get(clave)
        if valor is None:
            return None
        return json.loads(valor)
    except (RedisError, json.JSONDecodeError, Exception) as exc:
        logger.warning("Error al leer clave '%s' en Redis: %s", clave, exc)
        return None


def guardar_json(clave: str, valor: Any, ttl: Optional[int] = None) -> bool:
    """Almacena un valor serializado a JSON en Redis con un TTL opcional en segundos.

    Retorna True si la operación fue exitosa, o False en caso de fallo.
    """
    cliente = obtener_cliente_redis()
    if cliente is None:
        return False
    try:
        serializado = json.dumps(valor, default=str)
        if ttl and ttl > 0:
            cliente.set(clave, serializado, ex=ttl)
        else:
            cliente.set(clave, serializado)
        return True
    except (RedisError, TypeError, Exception) as exc:
        logger.warning("Error al guardar clave '%s' en Redis: %s", clave, exc)
        return False


def eliminar_clave(clave: str) -> bool:
    """Elimina una clave específica de Redis. Retorna True si se ejecutó."""
    cliente = obtener_cliente_redis()
    if cliente is None:
        return False
    try:
        cliente.delete(clave)
        return True
    except (RedisError, Exception) as exc:
        logger.warning("Error al eliminar clave '%s' en Redis: %s", clave, exc)
        return False
