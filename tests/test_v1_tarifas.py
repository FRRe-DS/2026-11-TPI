"""Tests unitarios para el dominio Tarifas del contrato oficial /api/v1/tarifas/... (Etapa 2)."""
import uuid

from sqlalchemy import update

from app.models.tarifas import ReglaTarifa
from app.services.tarifas_v1 import invalidar_cache_reglas


def test_estimar_tarifa_v1_exitoso_y_tolera_mayusculas(client):
    # Tolerar AUTO/MOTO y fecha_hora opcional
    res = client.post(
        "/api/v1/tarifas/estimaciones",
        json={
            "tipo_vehiculo": "AUTO",
            "distancia_km": 8.2,
            "duracion_estimada_min": 18,
            "fecha_hora": "2026-12-01T15:00:00Z",
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["moneda"] == "ARS"
    assert "regla_id" in data
    desglose = data["desglose"]
    assert desglose["tarifa_base"] == 500.0
    assert desglose["cargo_distancia"] == 1230.0  # 150 * 8.2
    assert desglose["cargo_tiempo"] == 900.0      # 50 * 18
    assert desglose["multiplicador_demanda"] == 1.0
    assert desglose["total"] == 2630.0


def test_estimar_tarifa_v1_aplica_minima_y_multiplicador(client):
    res = client.post(
        "/api/v1/tarifas/estimaciones",
        json={
            "tipo_vehiculo": "moto",
            "distancia_km": 0.5,
            "duracion_estimada_min": 1,
            "multiplicador_demanda": 1.0,
        },
    )
    assert res.status_code == 200
    # 350 + 50 + 35 = 435 < minima (500)
    assert res.json()["desglose"]["total"] == 500.0


def test_estimar_tarifa_v1_sin_regla_activa_devuelve_422(client, db_session):
    db_session.execute(
        update(ReglaTarifa).where(ReglaTarifa.tipo_vehiculo == "moto").values(activa=False)
    )
    db_session.commit()
    invalidar_cache_reglas("moto")

    res = client.post(
        "/api/v1/tarifas/estimaciones",
        json={"tipo_vehiculo": "moto", "distancia_km": 2.0, "duracion_estimada_min": 5},
    )
    assert res.status_code == 422
    assert res.headers["content-type"].startswith("application/problem+json")
    assert res.json()["type"] == "/errores/sin-regla-activa"


def test_tarifa_final_crear_consultar_y_duplicada_409(client):
    viaje_id = str(uuid.uuid4())
    res_post = client.post(
        f"/api/v1/tarifas/viajes/{viaje_id}/tarifa-final",
        json={
            "tipo_vehiculo": "auto",
            "distancia_real_km": 10.0,
            "duracion_real_min": 20.0,
        },
    )
    assert res_post.status_code == 201
    assert res_post.headers["Location"] == f"/api/v1/tarifas/viajes/{viaje_id}/tarifa-final"
    data = res_post.json()
    assert data["viaje_id"] == viaje_id
    assert data["desglose"]["total"] == 3000.0

    # Consultar GET -> 200
    res_get = client.get(f"/api/v1/tarifas/viajes/{viaje_id}/tarifa-final")
    assert res_get.status_code == 200
    assert res_get.json()["desglose"]["total"] == 3000.0

    # Segundo POST al mismo viaje_id -> 409
    res_dup = client.post(
        f"/api/v1/tarifas/viajes/{viaje_id}/tarifa-final",
        json={
            "tipo_vehiculo": "auto",
            "distancia_real_km": 10.0,
            "duracion_real_min": 20.0,
        },
    )
    assert res_dup.status_code == 409
    assert res_dup.json()["type"] == "/errores/tarifa-final-existente"


def test_tarifa_final_inexistente_404(client):
    viaje_id = str(uuid.uuid4())
    res = client.get(f"/api/v1/tarifas/viajes/{viaje_id}/tarifa-final")
    assert res.status_code == 404


def test_reglas_crud_paginacion_y_desactivacion_automatica(client):
    # Listar paginado inicial (2 semillas: auto y moto)
    res_list = client.get("/api/v1/tarifas/reglas?solo_activas=true&page=0&size=10")
    assert res_list.status_code == 200
    pag = res_list.json()
    assert pag["total_elementos"] == 2
    assert len(pag["items"]) == 2

    # Crear nueva regla activa para auto -> debe desactivar la anterior y actualizar estimación
    res_create = client.post(
        "/api/v1/tarifas/reglas",
        json={
            "tipo_vehiculo": "auto",
            "tarifa_base": 1000.0,
            "precio_por_km": 200.0,
            "precio_por_minuto": 100.0,
            "tarifa_minima": 1500.0,
            "cargo_cancelacion": 500.0,
            "activa": True,
        },
    )
    assert res_create.status_code == 201
    regla_nueva = res_create.json()
    regla_id = regla_nueva["id"]
    assert res_create.headers["Location"] == f"/api/v1/tarifas/reglas/{regla_id}"

    # Solo debe quedar 1 regla activa para auto
    res_activas_auto = client.get("/api/v1/tarifas/reglas?tipo_vehiculo=auto&solo_activas=true")
    assert res_activas_auto.status_code == 200
    assert res_activas_auto.json()["total_elementos"] == 1
    assert res_activas_auto.json()["items"][0]["id"] == regla_id

    # Consultar GET por ID
    res_get = client.get(f"/api/v1/tarifas/reglas/{regla_id}")
    assert res_get.status_code == 200
    assert res_get.json()["tarifa_base"] == 1000.0

    # PATCH parcial -> actualiza solo tarifa_base
    res_patch = client.patch(
        f"/api/v1/tarifas/reglas/{regla_id}",
        json={"tarifa_base": 1200.0},
    )
    assert res_patch.status_code == 200
    assert res_patch.json()["tarifa_base"] == 1200.0

    # La estimación debe reflejar el caché invalidado y el nuevo valor (1200 + 200*1 + 100*1 = 1500)
    res_est = client.post(
        "/api/v1/tarifas/estimaciones",
        json={"tipo_vehiculo": "auto", "distancia_km": 1.0, "duracion_estimada_min": 1.0},
    )
    assert res_est.status_code == 200
    assert res_est.json()["desglose"]["total"] == 1500.0
