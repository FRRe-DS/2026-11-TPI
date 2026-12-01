"""
Tests unitarios para el contrato oficial v1.1.0:
- CRUD /api/v1/medios-pago (RF-7.2, RF-7.7, RNF-19)
- `metodo` opcional en POST /api/v1/pagos y POST /api/v1/cargos-cancelacion
- Cobro diferido de cargo por cancelación al registrar tarjeta/billetera
- Claim plano `roles` (`m7-token`) y control de rol OPERADOR/servicio en escritura
"""
from datetime import datetime, timedelta, timezone
import uuid

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt

from app.core.config import settings
from app.core.security import set_custom_key_resolver


def _crear_tarifa_final(client, viaje_id: str) -> None:
    res = client.post(
        f"/api/v1/tarifas/viajes/{viaje_id}/tarifa-final",
        json={
            "tipo_vehiculo": "auto",
            "distancia_real_km": 10.0,
            "duracion_real_min": 20.0,
        },
    )
    assert res.status_code == 201, res.text


def test_crud_medios_pago_v1_y_nunca_expone_token_pasarela(client):
    cliente_id = str(uuid.uuid4())

    # 1. Validaciones de negocio según tipo (422)
    r_bad_tar = client.post(
        "/api/v1/medios-pago",
        json={"cliente_id": cliente_id, "tipo": "tarjeta"},
    )
    assert r_bad_tar.status_code == 422

    r_bad_ef = client.post(
        "/api/v1/medios-pago",
        json={
            "cliente_id": cliente_id,
            "tipo": "efectivo",
            "token_pasarela": "tok_no_permitido",
        },
    )
    assert r_bad_ef.status_code == 422

    r_bad_bill = client.post(
        "/api/v1/medios-pago",
        json={
            "cliente_id": cliente_id,
            "tipo": "billetera_virtual",
            "token_pasarela": "tok_mp_123",
            "ultimos_4": "1234",
        },
    )
    assert r_bad_bill.status_code == 422

    # 2. Primer medio registrado queda automáticamente predeterminado y no expone token_pasarela
    r1 = client.post(
        "/api/v1/medios-pago",
        json={
            "cliente_id": cliente_id,
            "tipo": "tarjeta",
            "token_pasarela": "tok_secreto_visa_999",
            "ultimos_4": "4242",
            "alias": "Visa personal",
        },
    )
    assert r1.status_code == 201, r1.text
    m1 = r1.json()
    assert r1.headers["Location"] == f"/api/v1/medios-pago/{m1['id']}"
    assert m1["predeterminado"] is True
    assert m1["ultimos_4"] == "4242"
    assert m1["alias"] == "Visa personal"
    assert "token_pasarela" not in m1

    # 3. Segundo medio (efectivo) sin predeterminado=True
    r2 = client.post(
        "/api/v1/medios-pago",
        json={"cliente_id": cliente_id, "tipo": "efectivo", "alias": "Efectivo"},
    )
    assert r2.status_code == 201, r2.text
    m2 = r2.json()
    assert m2["predeterminado"] is False

    # 4. Listar: predeterminado primero
    r_list = client.get(f"/api/v1/medios-pago?cliente_id={cliente_id}")
    assert r_list.status_code == 200
    items = r_list.json()["items"]
    assert len(items) == 2
    assert items[0]["id"] == m1["id"]
    assert all("token_pasarela" not in item for item in items)

    # 5. PATCH: cambiar alias y elegir m2 como predeterminado
    r_patch = client.patch(
        f"/api/v1/medios-pago/{m2['id']}",
        json={"predeterminado": True, "alias": "Cash diario"},
    )
    assert r_patch.status_code == 200, r_patch.text
    assert r_patch.json()["predeterminado"] is True
    assert r_patch.json()["alias"] == "Cash diario"

    # Ahora m2 aparece primero y m1 dejó de ser predeterminado
    items_post = client.get(f"/api/v1/medios-pago?cliente_id={cliente_id}").json()["items"]
    assert items_post[0]["id"] == m2["id"]
    assert items_post[0]["predeterminado"] is True
    assert items_post[1]["id"] == m1["id"]
    assert items_post[1]["predeterminado"] is False

    # 6. DELETE: baja lógica (204) + idempotencia en repetición + 404 en PATCH posterior
    r_del_1 = client.delete(f"/api/v1/medios-pago/{m2['id']}")
    assert r_del_1.status_code == 204
    r_del_2 = client.delete(f"/api/v1/medios-pago/{m2['id']}")
    assert r_del_2.status_code == 204
    r_patch_baja = client.patch(
        f"/api/v1/medios-pago/{m2['id']}", json={"alias": "Otro"}
    )
    assert r_patch_baja.status_code == 404

    # Listado solo devuelve los vigentes (m1)
    items_final = client.get(f"/api/v1/medios-pago?cliente_id={cliente_id}").json()["items"]
    assert [i["id"] for i in items_final] == [m1["id"]]


def test_pago_sin_metodo_usa_predeterminado_o_efectivo(client):
    cliente_id = str(uuid.uuid4())
    beneficiario_id = str(uuid.uuid4())

    # Sin medios registrados -> fallback a efectivo (aprobado en el acto)
    viaje_1 = str(uuid.uuid4())
    _crear_tarifa_final(client, viaje_1)
    r_ef = client.post(
        "/api/v1/pagos",
        json={
            "viaje_id": viaje_1,
            "cliente_id": cliente_id,
            "beneficiario_id": beneficiario_id,
            "monto": 3000.0,
        },
        headers={"Idempotency-Key": f"idem-sin-met-1-{viaje_1}"},
    )
    assert r_ef.status_code == 201, r_ef.text
    assert r_ef.json()["metodo"] == "efectivo"
    assert r_ef.json()["estado"] == "aprobado"

    # Con tarjeta predeterminada -> usa tarjeta (pendiente de pasarela)
    r_reg = client.post(
        "/api/v1/medios-pago",
        json={
            "cliente_id": cliente_id,
            "tipo": "tarjeta",
            "token_pasarela": "tok_card_abc",
            "ultimos_4": "1111",
        },
    )
    assert r_reg.status_code == 201
    viaje_2 = str(uuid.uuid4())
    _crear_tarifa_final(client, viaje_2)
    r_tar = client.post(
        "/api/v1/pagos",
        json={
            "viaje_id": viaje_2,
            "cliente_id": cliente_id,
            "beneficiario_id": beneficiario_id,
            "monto": 3000.0,
        },
        headers={"Idempotency-Key": f"idem-sin-met-2-{viaje_2}"},
    )
    assert r_tar.status_code == 201, r_tar.text
    assert r_tar.json()["metodo"] == "tarjeta"
    assert r_tar.json()["estado"] == "pendiente"


def test_cargo_cancelacion_sin_metodo_se_cobra_al_registrar_tarjeta(client):
    cliente_id = str(uuid.uuid4())
    reserva_1 = str(uuid.uuid4())

    # 1. Cliente sin tarjeta/billetera -> cargo queda pendiente con metodo=None
    r_cargo = client.post(
        "/api/v1/cargos-cancelacion",
        json={
            "reserva_id": reserva_1,
            "cliente_id": cliente_id,
            "tipo_vehiculo": "auto",
            "motivo": "Cancelación tardía sin tarjeta cargada",
        },
        headers={"Idempotency-Key": f"idem-cargo-pend-{reserva_1}"},
    )
    assert r_cargo.status_code == 201, r_cargo.text
    cargo_id = r_cargo.json()["id"]
    assert r_cargo.json()["estado"] == "pendiente"
    assert r_cargo.json()["metodo"] is None

    # 2. Cliente registra billetera virtual -> el cargo pendiente se envía a pasarela con ese método
    r_mp = client.post(
        "/api/v1/medios-pago",
        json={
            "cliente_id": cliente_id,
            "tipo": "billetera_virtual",
            "token_pasarela": "tok_wallet_777",
            "alias": "Mercado Pago",
        },
    )
    assert r_mp.status_code == 201, r_mp.text

    cargo_actualizado = client.get(f"/api/v1/pagos/{cargo_id}").json()
    assert cargo_actualizado["metodo"] == "billetera_virtual"
    assert cargo_actualizado["estado"] == "pendiente"

    # 3. Cliente pasa su predeterminado a efectivo; un nuevo cargo sin metodo usa igual la billetera registrada
    r_ef_pred = client.post(
        "/api/v1/medios-pago",
        json={
            "cliente_id": cliente_id,
            "tipo": "efectivo",
            "predeterminado": True,
        },
    )
    assert r_ef_pred.status_code == 201
    reserva_2 = str(uuid.uuid4())
    r_cargo_2 = client.post(
        "/api/v1/cargos-cancelacion",
        json={
            "reserva_id": reserva_2,
            "cliente_id": cliente_id,
            "tipo_vehiculo": "auto",
            "motivo": "Segunda cancelación",
        },
        headers={"Idempotency-Key": f"idem-cargo-2-{reserva_2}"},
    )
    assert r_cargo_2.status_code == 201, r_cargo_2.text
    assert r_cargo_2.json()["metodo"] == "billetera_virtual"


def test_claim_roles_plano_y_control_rol_operador_en_escritura(client, monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    issuer = settings.KEYCLOAK_ISSUER.split(",")[0].strip()

    monkeypatch.setattr(settings, "AUTH_DISABLED", False)
    set_custom_key_resolver(lambda _tok: public_key)

    def _emitir_token(sub: str, scopes: str, roles: list[str]) -> str:
        ahora = datetime.now(timezone.utc)
        payload = {
            "sub": sub,
            "iss": issuer,
            "iat": int(ahora.timestamp()),
            "exp": int((ahora + timedelta(minutes=10)).timestamp()),
            "scope": scopes,
            "roles": roles,  # Claim plano de m7-token (Keycloak Grupo 6)
        }
        return jwt.encode(payload, private_key, algorithm="RS256")

    try:
        cliente_id = str(uuid.uuid4())
        otro_cliente_id = str(uuid.uuid4())

        # Token de CLIENTE que incluso incluye scopes de escritura (como advirtió Grupo 6)
        tok_cliente = _emitir_token(
            sub=cliente_id,
            scopes="tarifas:read tarifas:write pagos:read pagos:write liquidaciones:write",
            roles=["CLIENTE"],
        )
        headers_cli = {"Authorization": f"Bearer {tok_cliente}"}

        # 1. CLIENTE SÍ puede registrar y listar sus propios medios de pago
        r_ok = client.post(
            "/api/v1/medios-pago",
            json={"cliente_id": cliente_id, "tipo": "efectivo"},
            headers=headers_cli,
        )
        assert r_ok.status_code == 201, r_ok.text

        # 2. CLIENTE NO puede registrar ni consultar medios de otro cliente -> 403
        r_otro_post = client.post(
            "/api/v1/medios-pago",
            json={"cliente_id": otro_cliente_id, "tipo": "efectivo"},
            headers=headers_cli,
        )
        assert r_otro_post.status_code == 403
        r_otro_get = client.get(
            f"/api/v1/medios-pago?cliente_id={otro_cliente_id}",
            headers=headers_cli,
        )
        assert r_otro_get.status_code == 403

        # 3. CLIENTE NO puede crear reglas de tarifa ni liquidaciones aunque tenga el scope -> 403
        r_regla_403 = client.post(
            "/api/v1/tarifas/reglas",
            json={
                "tipo_vehiculo": "auto",
                "tarifa_base": 600.0,
                "precio_por_km": 200.0,
                "precio_por_minuto": 60.0,
                "tarifa_minima": 900.0,
                "cargo_cancelacion": 450.0,
                "activa": False,
            },
            headers=headers_cli,
        )
        assert r_regla_403.status_code == 403

        r_liq_403 = client.post(
            "/api/v1/liquidaciones",
            json={
                "beneficiario_id": otro_cliente_id,
                "periodo_desde": "2026-11-01",
                "periodo_hasta": "2026-11-30",
            },
            headers=headers_cli,
        )
        assert r_liq_403.status_code == 403

        # 4. OPERADOR con claim plano `roles: ["OPERADOR"]` SÍ puede crear reglas -> 201
        tok_operador = _emitir_token(
            sub=str(uuid.uuid4()),
            scopes="tarifas:read tarifas:write",
            roles=["OPERADOR"],
        )
        r_op = client.post(
            "/api/v1/tarifas/reglas",
            json={
                "tipo_vehiculo": "auto",
                "tarifa_base": 600.0,
                "precio_por_km": 200.0,
                "precio_por_minuto": 60.0,
                "tarifa_minima": 900.0,
                "cargo_cancelacion": 450.0,
                "activa": False,
            },
            headers={"Authorization": f"Bearer {tok_operador}"},
        )
        assert r_op.status_code == 201, r_op.text
    finally:
        set_custom_key_resolver(None)


def test_no_permite_medios_de_pago_duplicados(client):
    """Efectivo una sola vez por cliente y no se repite la misma tarjeta (409)."""
    cliente_id = str(uuid.uuid4())

    def registrar(**datos):
        return client.post("/api/v1/medios-pago", json={"cliente_id": cliente_id, **datos})

    # Efectivo: el segundo se rechaza
    assert registrar(tipo="efectivo", alias="Efectivo").status_code == 201
    r_ef_2 = registrar(tipo="efectivo", alias="Otro efectivo")
    assert r_ef_2.status_code == 409, r_ef_2.text
    assert r_ef_2.json()["type"] == "/errores/medio-pago-duplicado"

    # Tarjeta: misma terminación o mismo token se rechaza; otra tarjeta sí se acepta
    r_t1 = registrar(tipo="tarjeta", token_pasarela="tok_visa_1", ultimos_4="4242", alias="Visa")
    assert r_t1.status_code == 201, r_t1.text
    r_mismos_4 = registrar(tipo="tarjeta", token_pasarela="tok_visa_2", ultimos_4="4242", alias="Visa bis")
    assert r_mismos_4.status_code == 409, r_mismos_4.text
    assert r_mismos_4.json()["type"] == "/errores/medio-pago-duplicado"
    r_mismo_token = registrar(tipo="tarjeta", token_pasarela="tok_visa_1", ultimos_4="1111", alias="Visa ter")
    assert r_mismo_token.status_code == 409, r_mismo_token.text
    assert registrar(tipo="tarjeta", token_pasarela="tok_master_1", ultimos_4="5555", alias="Master").status_code == 201

    # Otro cliente puede registrar la misma terminación y su propio efectivo
    otro = str(uuid.uuid4())
    assert client.post("/api/v1/medios-pago", json={"cliente_id": otro, "tipo": "efectivo", "alias": "Efectivo"}).status_code == 201
    assert client.post(
        "/api/v1/medios-pago",
        json={"cliente_id": otro, "tipo": "tarjeta", "token_pasarela": "tok_visa_9", "ultimos_4": "4242", "alias": "Visa"},
    ).status_code == 201

    # Dado de baja, el medio se puede volver a registrar
    lista = client.get(f"/api/v1/medios-pago?cliente_id={cliente_id}").json()["items"]
    efectivo = next(m for m in lista if m["tipo"] == "efectivo")
    assert client.delete(f"/api/v1/medios-pago/{efectivo['id']}").status_code == 204
    assert registrar(tipo="efectivo", alias="Efectivo").status_code == 201
