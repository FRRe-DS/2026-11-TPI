import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    PROJECT_NAME: str = "M7 - Tarifas, Pagos y Liquidaciones"
    VERSION: str = "1.0.0"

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

    # Keycloak / Seguridad
    AUTH_DISABLED: bool = os.getenv("AUTH_DISABLED", "true").lower() == "true"
    KC_PASSWORD: str = os.getenv("KC_PASSWORD", "")
    M7_CLIENT_SECRET: str = os.getenv("M7_CLIENT_SECRET", "")

    # Dependencias externas y Resiliencia (RNF-06, RNF-13)
    # Si PASARELA_PAGO_URL está vacía, M7 opera en modo simulado local.
    PASARELA_PAGO_URL: str = os.getenv("PASARELA_PAGO_URL", "").strip()
    M4_UBICACION_URL: str = os.getenv("M4_UBICACION_URL", "").strip()
    M6_VIAJES_URL: str = os.getenv("M6_VIAJES_URL", "").strip()
    M9_RESERVAS_URL: str = os.getenv("M9_RESERVAS_URL", "").strip()

    HTTP_TIMEOUT_SEGUNDOS: float = float(os.getenv("HTTP_TIMEOUT_SEGUNDOS", "2.0"))
    HTTP_MAX_REINTENTOS: int = int(os.getenv("HTTP_MAX_REINTENTOS", "3"))
    HTTP_BACKOFF_BASE_SEGUNDOS: float = float(
        os.getenv("HTTP_BACKOFF_BASE_SEGUNDOS", "0.2")
    )
    CIRCUIT_BREAKER_FALLOS_MAX: int = int(os.getenv("CIRCUIT_BREAKER_FALLOS_MAX", "5"))
    CIRCUIT_BREAKER_RESET_SEGUNDOS: float = float(
        os.getenv("CIRCUIT_BREAKER_RESET_SEGUNDOS", "30.0")
    )


settings = Settings()
