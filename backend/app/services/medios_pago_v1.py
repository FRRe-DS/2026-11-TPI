"""
Lógica de negocio para el dominio Medios de Pago del contrato oficial v1.1.0:
/api/v1/medios-pago (RF-7.2, RF-7.7, RF-1.3, RNF-19).

Reglas clave del contrato v1.1.0:
- Tarjeta o billetera virtual requieren `token_pasarela`; nunca se recibe ni almacena el PAN.
- `token_pasarela` jamás se devuelve en ninguna respuesta.
- El primer medio activo del cliente queda automáticamente como `predeterminado=True`.
- Si el cliente tenía cargos por cancelación pendientes sin `metodo` y registra una
  tarjeta o billetera virtual, M7 los envía automáticamente a la pasarela.
- `DELETE` realiza baja lógica (`activo=False`) y es idempotente si ya estaba dado de baja.
- Un `CLIENTE` solo accede y modifica sus propios medios (`sub == cliente_id`).
"""
from datetime import datetime
from typing import Any, Dict, Optional, Sequence
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.clients.pasarela import pasarela_client
from app.core.contrato_utils import PaginacionParams, construir_pagina
from app.core.errors import ProblemaDominioError
from app.core.security import es_rol_restringido, verificar_dueno_recurso
from app.models.medios_pago import MedioPagoContrato
from app.models.pagos import MovimientoPago, PagoContrato
from app.schemas.medios_pago import MedioPagoCambiosV1, MedioPagoNuevoV1

TIPO_MEDIO_DUPLICADO = "/errores/medio-pago-duplicado"


def _verificar_acceso_medio_pago(usuario: Dict[str, Any], cliente_id: str) -> None:
    """Controla propiedad para CLIENTE y bloquea acceso de CONDUCTOR a medios ajenos."""
    verificar_dueno_recurso(usuario, cliente_id, "CLIENTE")
    if es_rol_restringido(usuario, "CONDUCTOR") and not es_rol_restringido(usuario, "CLIENTE"):
        raise StarletteHTTPException(
            status_code=403,
            detail="Solo el cliente titular o un operador puede gestionar medios de pago.",
        )


def resolver_metodo_pago_viaje(cliente_id: str, db: Session) -> str:
    """
    Resuelve el método para un pago sin `metodo` explícito (contrato v1.1.0):
    usa el medio predeterminado vigente del cliente; si no tiene ninguno, `efectivo`.
    """
    predeterminado = db.scalar(
        select(MedioPagoContrato).where(
            MedioPagoContrato.cliente_id == cliente_id,
            MedioPagoContrato.activo.is_(True),
            MedioPagoContrato.predeterminado.is_(True),
        )
    )
    if predeterminado is not None:
        return predeterminado.tipo
    return "efectivo"


def resolver_metodo_cargo_cancelacion(cliente_id: str, db: Session) -> Optional[str]:
    """
    Resuelve el método para un cargo de cancelación sin `metodo` explícito (contrato v1.1.0):
    1) Medio predeterminado vigente si es `tarjeta` o `billetera_virtual`.
    2) Si no, la última `tarjeta` o `billetera_virtual` vigente registrada.
    3) Si no tiene ninguna, devuelve `None` (el cargo queda pendiente esperando medio).
    """
    predeterminado = db.scalar(
        select(MedioPagoContrato).where(
            MedioPagoContrato.cliente_id == cliente_id,
            MedioPagoContrato.activo.is_(True),
            MedioPagoContrato.predeterminado.is_(True),
            MedioPagoContrato.tipo.in_(("tarjeta", "billetera_virtual")),
        )
    )
    if predeterminado is not None:
        return predeterminado.tipo

    ultimo_electronico = db.scalar(
        select(MedioPagoContrato)
        .where(
            MedioPagoContrato.cliente_id == cliente_id,
            MedioPagoContrato.activo.is_(True),
            MedioPagoContrato.tipo.in_(("tarjeta", "billetera_virtual")),
        )
        .order_by(MedioPagoContrato.creado_en.desc(), MedioPagoContrato.id.desc())
    )
    if ultimo_electronico is not None:
        return ultimo_electronico.tipo
    return None


def _verificar_medio_no_duplicado(
    datos: MedioPagoNuevoV1, existentes: Sequence[MedioPagoContrato]
) -> None:
    """
    Impide registrar dos veces el mismo medio activo para un cliente (409):
    - Efectivo: como máximo uno por cliente.
    - Tarjeta: no se repite la misma tarjeta (mismo token de pasarela o mismos últimos 4).
    - Billetera virtual: no se repite el mismo token de pasarela.
    """
    for existente in existentes:
        if datos.tipo == "efectivo" and existente.tipo == "efectivo":
            raise ProblemaDominioError(
                status=409,
                title="El efectivo ya está registrado",
                detail="El cliente ya tiene efectivo como medio de pago.",
                tipo=TIPO_MEDIO_DUPLICADO,
            )
        mismo_token = (
            datos.token_pasarela is not None
            and existente.token_pasarela == datos.token_pasarela
        )
        misma_tarjeta = (
            datos.tipo == "tarjeta"
            and existente.tipo == "tarjeta"
            and existente.ultimos_4 == datos.ultimos_4
        )
        if mismo_token or misma_tarjeta:
            es_tarjeta = datos.tipo == "tarjeta"
            raise ProblemaDominioError(
                status=409,
                title="La tarjeta ya está registrada" if es_tarjeta else "El medio de pago ya está registrado",
                detail=(
                    f"El cliente ya tiene una tarjeta terminada en {datos.ultimos_4}."
                    if es_tarjeta
                    else "El cliente ya tiene registrada esta billetera virtual."
                ),
                tipo=TIPO_MEDIO_DUPLICADO,
            )


def registrar_medio_pago_v1(
    datos: MedioPagoNuevoV1,
    usuario: Dict[str, Any],
    db: Session,
) -> Dict[str, Any]:
    """Registra un medio de pago del cliente y cobra cargos pendientes sin método si aplica."""
    cliente_id_str = str(datos.cliente_id)
    _verificar_acceso_medio_pago(usuario, cliente_id_str)

    existentes = db.scalars(
        select(MedioPagoContrato)
        .where(
            MedioPagoContrato.cliente_id == cliente_id_str,
            MedioPagoContrato.activo.is_(True),
        )
        .with_for_update()
    ).all()

    _verificar_medio_no_duplicado(datos, existentes)

    sera_predeterminado = True if not existentes else bool(datos.predeterminado)
    if sera_predeterminado:
        for existente in existentes:
            existente.predeterminado = False

    ahora = datetime.now()
    nuevo = MedioPagoContrato(
        id=str(uuid.uuid4()),
        cliente_id=cliente_id_str,
        tipo=datos.tipo,
        token_pasarela=datos.token_pasarela,
        ultimos_4=datos.ultimos_4,
        alias=datos.alias,
        predeterminado=sera_predeterminado,
        activo=True,
        creado_en=ahora,
        dado_de_baja_en=None,
    )
    db.add(nuevo)
    db.flush()

    # Regla v1.1.0: si el cliente tenía cargos por cancelación pendientes sin método
    # y registra una tarjeta o billetera virtual, M7 los envía a la pasarela.
    if datos.tipo in ("tarjeta", "billetera_virtual"):
        cargos_pendientes = db.scalars(
            select(PagoContrato)
            .where(
                PagoContrato.cliente_id == cliente_id_str,
                PagoContrato.concepto == "cargo_cancelacion",
                PagoContrato.estado == "pendiente",
                PagoContrato.metodo.is_(None),
            )
            .with_for_update()
        ).all()
        actor = str(usuario.get("sub") or "sistema")
        for cargo in cargos_pendientes:
            try:
                pasarela_client.autorizar(
                    viaje_id=str(cargo.viaje_id or cargo.reserva_id or cargo.id),
                    cliente_id=cliente_id_str,
                    monto=float(cargo.monto),
                    idempotency_key=f"cargo-medio-{cargo.id}-{nuevo.id}",
                )
            except Exception:
                db.rollback()
                raise
            cargo.metodo = datos.tipo
            cargo.actualizado_en = ahora
            db.add(
                MovimientoPago(
                    id=str(uuid.uuid4()),
                    pago_id=cargo.id,
                    tipo="registro",
                    monto=cargo.monto,
                    fecha=ahora,
                    actor=actor,
                    detalle=f"Cargo enviado a pasarela al registrar medio ({datos.tipo})",
                )
            )

    db.commit()
    db.refresh(nuevo)
    return nuevo.to_dict()


def listar_medios_pago_v1(
    db: Session,
    paginacion: PaginacionParams,
    usuario: Dict[str, Any],
    cliente_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Lista los medios vigentes (primero el predeterminado) con control de propiedad."""
    filtros = [MedioPagoContrato.activo.is_(True)]

    if es_rol_restringido(usuario, "CLIENTE"):
        sub = str(usuario.get("sub") or "")
        if cliente_id is not None and cliente_id != sub:
            verificar_dueno_recurso(usuario, cliente_id, "CLIENTE")
        filtros.append(MedioPagoContrato.cliente_id == sub)
    elif es_rol_restringido(usuario, "CONDUCTOR"):
        raise StarletteHTTPException(
            status_code=403,
            detail="Solo el cliente titular o un operador puede consultar medios de pago.",
        )
    elif cliente_id is not None:
        filtros.append(MedioPagoContrato.cliente_id == cliente_id)

    total = int(
        db.scalar(
            select(func.count()).select_from(MedioPagoContrato).where(*filtros)
        )
        or 0
    )
    items = db.scalars(
        select(MedioPagoContrato)
        .where(*filtros)
        .order_by(
            MedioPagoContrato.predeterminado.desc(),
            MedioPagoContrato.creado_en.desc(),
            MedioPagoContrato.id.asc(),
        )
        .offset(paginacion.offset)
        .limit(paginacion.size)
    ).all()

    return construir_pagina(
        items=[m.to_dict() for m in items],
        total_elementos=total,
        page=paginacion.page,
        size=paginacion.size,
    )


def actualizar_medio_pago_v1(
    medio_pago_id: str,
    datos: MedioPagoCambiosV1,
    usuario: Dict[str, Any],
    db: Session,
) -> Dict[str, Any]:
    """Actualiza alias y/o marca el medio como predeterminado (404 si no existe o está dado de baja)."""
    medio = db.scalar(
        select(MedioPagoContrato)
        .where(
            MedioPagoContrato.id == medio_pago_id,
            MedioPagoContrato.activo.is_(True),
        )
        .with_for_update()
    )
    if medio is None:
        raise StarletteHTTPException(status_code=404, detail="Medio de pago no encontrado.")

    _verificar_acceso_medio_pago(usuario, medio.cliente_id)

    if datos.predeterminado is True:
        otros = db.scalars(
            select(MedioPagoContrato)
            .where(
                MedioPagoContrato.cliente_id == medio.cliente_id,
                MedioPagoContrato.activo.is_(True),
                MedioPagoContrato.id != medio.id,
            )
            .with_for_update()
        ).all()
        for otro in otros:
            otro.predeterminado = False
        medio.predeterminado = True

    if datos.alias is not None:
        medio.alias = datos.alias

    db.commit()
    db.refresh(medio)
    return medio.to_dict()


def eliminar_medio_pago_v1(
    medio_pago_id: str,
    usuario: Dict[str, Any],
    db: Session,
) -> None:
    """Da de baja lógica un medio de pago (idempotente si ya estaba dado de baja)."""
    medio = db.scalar(
        select(MedioPagoContrato)
        .where(MedioPagoContrato.id == medio_pago_id)
        .with_for_update()
    )
    if medio is None:
        raise StarletteHTTPException(status_code=404, detail="Medio de pago no encontrado.")

    _verificar_acceso_medio_pago(usuario, medio.cliente_id)

    if not medio.activo:
        return

    medio.activo = False
    medio.predeterminado = False
    medio.dado_de_baja_en = datetime.now()
    db.commit()
