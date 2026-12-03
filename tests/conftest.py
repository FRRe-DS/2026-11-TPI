import os
import sys
from decimal import Decimal
from pathlib import Path
import pytest

# Aislar los tests del `.env` local: `load_dotenv()` no pisa variables ya definidas, así que
# vaciarlas acá (antes de importar la app) deja la pasarela en modo simulado aunque el `.env`
# apunte a Mercado Pago. Sin esto, los tests fallan o hasta cobran contra el Sandbox real.
# Los tests de Mercado Pago construyen su propio cliente con `httpx.MockTransport`.
for _variable in ("PASARELA_PAGO_URL", "PASARELA_PROVEEDOR", "MP_ACCESS_TOKEN", "MP_WEBHOOK_SECRET", "MP_NOTIFICATION_URL"):
    os.environ[_variable] = ""
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Asegurar que el directorio backend/ esté en sys.path tanto para ejecución local como pytest
BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.session import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import ParametroTarifa, ReglaTarifa  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.redis import establecer_cliente_redis_para_tests  # noqa: E402
from app.core.rabbitmq import limpiar_eventos_en_memoria  # noqa: E402

try:
    import fakeredis

    _FAKEREDIS_DISPONIBLE = True
except ImportError:
    _FAKEREDIS_DISPONIBLE = False

# Base de datos SQLite en memoria para tests rápidos, aislados y reproducibles con SQLAlchemy ORM
TEST_ENGINE = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=TEST_ENGINE)


def _seed_tarifas(session) -> None:
    """Inserta los parámetros iniciales de tarifa (auto y moto) equivalentes a init-db/01-init.sql."""
    existentes = session.scalars(select(ParametroTarifa)).all()
    if not existentes:
        session.add_all(
            [
                ParametroTarifa(
                    tipo_vehiculo="auto",
                    base=Decimal("500.00"),
                    por_km=Decimal("150.00"),
                    por_min=Decimal("50.00"),
                    minima=Decimal("800.00"),
                    cargo_cancelacion=Decimal("400.00"),
                    comision_pct=Decimal("15.00"),
                ),
                ParametroTarifa(
                    tipo_vehiculo="moto",
                    base=Decimal("350.00"),
                    por_km=Decimal("100.00"),
                    por_min=Decimal("35.00"),
                    minima=Decimal("500.00"),
                    cargo_cancelacion=Decimal("250.00"),
                    comision_pct=Decimal("12.00"),
                ),
            ]
        )
        session.commit()

    reglas_existentes = session.scalars(select(ReglaTarifa)).all()
    if not reglas_existentes:
        session.add_all(
            [
                ReglaTarifa(
                    tipo_vehiculo="auto",
                    tarifa_base=Decimal("500.00"),
                    precio_por_km=Decimal("150.00"),
                    precio_por_minuto=Decimal("50.00"),
                    tarifa_minima=Decimal("800.00"),
                    cargo_cancelacion=Decimal("400.00"),
                    activa=True,
                ),
                ReglaTarifa(
                    tipo_vehiculo="moto",
                    tarifa_base=Decimal("350.00"),
                    precio_por_km=Decimal("100.00"),
                    precio_por_minuto=Decimal("35.00"),
                    tarifa_minima=Decimal("500.00"),
                    cargo_cancelacion=Decimal("250.00"),
                    activa=True,
                ),
            ]
        )
        session.commit()


@pytest.fixture(autouse=True)
def _desactivar_rabbitmq_real_en_unit_tests(request):
    """Evita demoras de conexión TCP a RabbitMQ local en tests unitarios (RNF-10)."""
    if request.node.name == "test_degradacion_elegante_cuando_broker_no_disponible":
        yield
        return
    prev = settings.RABBITMQ_ENABLED
    settings.RABBITMQ_ENABLED = False
    try:
        yield
    finally:
        settings.RABBITMQ_ENABLED = prev


@pytest.fixture
def db_session():
    """Crea las tablas del modelo ORM, carga las tarifas semilla y limpia al finalizar cada test."""
    Base.metadata.create_all(bind=TEST_ENGINE)
    session = TestingSessionLocal()
    _seed_tarifas(session)

    limpiar_eventos_en_memoria()

    fake_redis_instance = None
    if _FAKEREDIS_DISPONIBLE:
        fake_redis_instance = fakeredis.FakeRedis(decode_responses=True)
        establecer_cliente_redis_para_tests(fake_redis_instance)

    try:
        yield session
    finally:
        if fake_redis_instance is not None:
            fake_redis_instance.flushall()
            establecer_cliente_redis_para_tests(None)
        session.close()
        Base.metadata.drop_all(bind=TEST_ENGINE)


@pytest.fixture
def client(db_session):
    """Fixture que provee un cliente HTTP con la sesión de prueba inyectada vía Depends(get_db)."""
    def _override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)
