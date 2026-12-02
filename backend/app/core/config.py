import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    PROJECT_NAME: str = "M7 - Tarifas, Pagos y Liquidaciones"
    VERSION: str = "1.1.0"

    # CORS
    CORS_ORIGINS_RAW: str = os.getenv("CORS_ORIGINS", "*").strip()
    CORS_ORIGINS: list[str] = [
        origen.strip()
        for origen in CORS_ORIGINS_RAW.split(",")
        if origen.strip()
    ] or ["*"]

    # Configuración de base de datos MySQL
    DB_HOST: str = os.getenv("DB_HOST", "localhost")
    DB_PORT: int = int(os.getenv("DB_PORT", "3306"))
    MYSQL_USER: str = os.getenv("MYSQL_USER", "m7")
    MYSQL_PASSWORD: str = os.getenv("MYSQL_PASSWORD", "admin")
    MYSQL_DATABASE: str = os.getenv("MYSQL_DATABASE", "m7")
    DATABASE_URL: str = os.getenv(
        "DATABASE_URL",
        f"mysql+pymysql://{MYSQL_USER}:{MYSQL_PASSWORD}@{DB_HOST}:{DB_PORT}/{MYSQL_DATABASE}",
    )

    # Keycloak / Seguridad (RNF-12)
    AUTH_DISABLED: bool = os.getenv("AUTH_DISABLED", "true").lower() in ("true", "1", "yes")
    KC_PASSWORD: str = os.getenv("KC_PASSWORD", "")
    M7_CLIENT_SECRET: str = os.getenv("M7_CLIENT_SECRET", "")
    KEYCLOAK_URL: str = os.getenv("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
    KEYCLOAK_REALM: str = os.getenv("KEYCLOAK_REALM", "ds-2026-realm")
    KEYCLOAK_ISSUER_URI: str = os.getenv("KEYCLOAK_ISSUER_URI", "").strip().rstrip("/")
    KEYCLOAK_ISSUER: str = os.getenv(
        "KEYCLOAK_ISSUER",
        f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}",
    )
    KEYCLOAK_CERTS_URL: str = os.getenv(
        "KEYCLOAK_CERTS_URL",
        f"{KEYCLOAK_ISSUER_URI or f'{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}'}/protocol/openid-connect/certs",
    )
    KEYCLOAK_AUDIENCE: str = os.getenv("KEYCLOAK_AUDIENCE", "").strip()
    KEYCLOAK_ALGORITHM: str = os.getenv("KEYCLOAK_ALGORITHM", "RS256")

    # Dependencias externas y Resiliencia (RNF-06, RNF-07, RNF-13)
    # Si PASARELA_PAGO_URL está vacía, M7 opera en modo simulado local.
    PASARELA_PAGO_URL: str = os.getenv("PASARELA_PAGO_URL", "").strip()
    WEBHOOK_PASARELA_SECRET: str = os.getenv("WEBHOOK_PASARELA_SECRET", "").strip()

    # Adaptador de Mercado Pago (RNF-06). `auto`: se activa si PASARELA_PAGO_URL apunta a
    # mercadopago.com y hay MP_ACCESS_TOKEN. `generica`: contrato propio /autorizaciones.
    PASARELA_PROVEEDOR: str = os.getenv("PASARELA_PROVEEDOR", "auto").strip().lower()
    MP_ACCESS_TOKEN: str = os.getenv("MP_ACCESS_TOKEN", "").strip()
    MP_WEBHOOK_SECRET: str = os.getenv("MP_WEBHOOK_SECRET", "").strip()
    MP_NOTIFICATION_URL: str = os.getenv("MP_NOTIFICATION_URL", "").strip()
    MP_CAPTURE_INMEDIATO: bool = os.getenv("MP_CAPTURE_INMEDIATO", "true").lower() in (
        "true",
        "1",
        "yes",
    )
    # RNF-19: M7 no guarda emails reales; en Sandbox usar el email del comprador de prueba.
    MP_DEFAULT_PAYER_EMAIL: str = os.getenv(
        "MP_DEFAULT_PAYER_EMAIL", "comprador.prueba@m7.tpi.local"
    ).strip()
    M4_UBICACION_URL: str = os.getenv("M4_UBICACION_URL", "").strip()
    M6_VIAJES_URL: str = os.getenv("M6_VIAJES_URL", "").strip()
    M8_NOTIFICACIONES_URL: str = os.getenv("M8_NOTIFICACIONES_URL", "").strip()
    M9_RESERVAS_URL: str = os.getenv("M9_RESERVAS_URL", "").strip()
    M7_CLIENT_ID: str = os.getenv("M7_CLIENT_ID", "m7-tarifas").strip()
    KEYCLOAK_TOKEN_URL: str = os.getenv(
        "KEYCLOAK_TOKEN_URL",
        f"{KEYCLOAK_ISSUER_URI or f'{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}'}/protocol/openid-connect/token",
    )

    HTTP_TIMEOUT_SEGUNDOS: float = float(os.getenv("HTTP_TIMEOUT_SEGUNDOS", "2.0"))
    HTTP_MAX_REINTENTOS: int = int(os.getenv("HTTP_MAX_REINTENTOS", "3"))
    HTTP_BACKOFF_BASE_SEGUNDOS: float = float(
        os.getenv("HTTP_BACKOFF_BASE_SEGUNDOS", "0.2")
    )
    CIRCUIT_BREAKER_FALLOS_MAX: int = int(os.getenv("CIRCUIT_BREAKER_FALLOS_MAX", "5"))
    CIRCUIT_BREAKER_RESET_SEGUNDOS: float = float(
        os.getenv("CIRCUIT_BREAKER_RESET_SEGUNDOS", "30.0")
    )

    # Redis / Caché y Estado Efímero (RNF-11)
    REDIS_HOST: str = os.getenv("REDIS_HOST", "localhost")
    REDIS_PORT: int = int(os.getenv("REDIS_PORT", "6379"))
    REDIS_DB: int = int(os.getenv("REDIS_DB", "0"))
    REDIS_PASSWORD: str = os.getenv("REDIS_PASSWORD", "").strip()
    REDIS_ENABLED: bool = os.getenv("REDIS_ENABLED", "true").lower() in (
        "true",
        "1",
        "yes",
    )
    REDIS_TTL_PARAMETROS: int = int(os.getenv("REDIS_TTL_PARAMETROS", "300"))
    REDIS_TTL_IDEMPOTENCIA: int = int(os.getenv("REDIS_TTL_IDEMPOTENCIA", "86400"))

    # Mensajería Asíncrona (RabbitMQ - RNF-10)
    RABBITMQ_HOST: str = os.getenv("RABBITMQ_HOST", "localhost")
    RABBITMQ_PORT: int = int(os.getenv("RABBITMQ_PORT", "5672"))
    RABBITMQ_USER: str = os.getenv("RABBITMQ_USER", "guest")
    RABBITMQ_PASSWORD: str = os.getenv("RABBITMQ_PASSWORD", "guest")
    RABBITMQ_VHOST: str = os.getenv("RABBITMQ_VHOST", "/")
    RABBITMQ_EXCHANGE: str = os.getenv("RABBITMQ_EXCHANGE", "transporte.eventos")
    RABBITMQ_M8_EXCHANGE: str = os.getenv("RABBITMQ_M8_EXCHANGE", "movilidad.eventos")
    RABBITMQ_M8_APP_ID: str = os.getenv(
        "RABBITMQ_M8_APP_ID", "m7-tarifas-pagos-liquidaciones"
    )
    RABBITMQ_M6_EXCHANGE: str = os.getenv("RABBITMQ_M6_EXCHANGE", "m6.events")
    RABBITMQ_M6_QUEUE: str = os.getenv("RABBITMQ_M6_QUEUE", "m7.trips")
    RABBITMQ_M6_ROUTING_KEYS: str = os.getenv(
        "RABBITMQ_M6_ROUTING_KEYS",
        "trip.created,trip.completed,trip.cancelled,viaje.finalizado,viaje.cancelado",
    )
    CARGO_CANCELACION_GRACIA_SEGUNDOS: int = int(
        os.getenv("CARGO_CANCELACION_GRACIA_SEGUNDOS", "300")
    )
    RABBITMQ_ENABLED: bool = os.getenv("RABBITMQ_ENABLED", "true").lower() in (
        "true",
        "1",
        "yes",
    )


settings = Settings()
