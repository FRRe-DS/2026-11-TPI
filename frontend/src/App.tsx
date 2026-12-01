import { useState, type FormEvent, type ReactNode } from 'react'
import {
  estimateFare,
  getBalance,
  getPaymentMethods,
  getPayments,
  getSettlements,
  registerPaymentMethod,
  removePaymentMethod,
  updatePaymentMethod,
  type Balance,
  type FareEstimate,
  type Payment,
  type PaymentMethod,
  type PaymentMethodType,
  type Settlement,
} from './api'
import { useActionRunner, type ActionFeedback } from './useActionRunner'
import './App.css'

type SectionId = 'fare' | 'methods' | 'payments' | 'driver'

const navigation: { id: SectionId; number: string; label: string; caption: string }[] = [
  { id: 'fare', number: '01', label: 'Tarifa', caption: 'Estimar un viaje' },
  { id: 'methods', number: '02', label: 'Medios de pago', caption: 'Administrar métodos' },
  { id: 'payments', number: '03', label: 'Pagos', caption: 'Ver movimientos' },
  { id: 'driver', number: '04', label: 'Conductor / Operador', caption: 'Saldo y liquidaciones' },
]

const sectionCopy: Record<SectionId, { kicker: string; title: string; description: string; icon: string }> = {
  fare: {
    kicker: 'Cliente · Simulación',
    title: 'Estimá tu viaje',
    description: 'Calculá un valor orientativo con la distancia y duración previstas.',
    icon: '≈',
  },
  methods: {
    kicker: 'Cliente · Preferencias',
    title: 'Medios de pago',
    description: 'Consultá, agregá y administrá los medios asociados a un cliente.',
    icon: '▤',
  },
  payments: {
    kicker: 'Cliente · Actividad',
    title: 'Tus pagos',
    description: 'Revisá los pagos y cargos asociados a un identificador de cliente.',
    icon: '↗',
  },
  driver: {
    kicker: 'Conductor / Operador · Finanzas',
    title: 'Saldo y liquidaciones',
    description: 'Consultá el saldo disponible y los períodos liquidados.',
    icon: '$',
  },
}

function Field({
  label,
  hint,
  children,
}: {
  label: string
  hint?: string
  children: ReactNode
}) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint && <small className="field-hint">{hint}</small>}
    </label>
  )
}

function CardHeading({
  icon,
  title,
  description,
}: {
  icon: string
  title: string
  description: string
}) {
  return (
    <div className="card-heading">
      <span className="card-icon" aria-hidden="true">{icon}</span>
      <div>
        <h2>{title}</h2>
        <p>{description}</p>
      </div>
    </div>
  )
}

function SectionHeading({ section }: { section: SectionId }) {
  const content = sectionCopy[section]
  return (
    <header className="page-heading">
      <div>
        <span className="page-kicker">{content.kicker}</span>
        <h1>{content.title}</h1>
        <p>{content.description}</p>
      </div>
      <span className="section-stamp" aria-hidden="true">{content.icon}</span>
    </header>
  )
}

function FeedbackPanel({
  feedback,
  pending,
  retryAvailable,
  canCancel,
  onRetry,
  onCancel,
}: {
  feedback: ActionFeedback | null
  pending: boolean
  retryAvailable: boolean
  canCancel: boolean
  onRetry: () => void
  onCancel: () => void
}) {
  if (!feedback) return null

  const icon = feedback.state === 'confirmation'
    ? '✓'
    : feedback.state === 'cancellation'
      ? '↗'
      : feedback.state === 'loading' || feedback.state === 'recovery'
        ? ''
        : '!'

  return (
    <div
      className={`feedback feedback--${feedback.state}`}
      role={feedback.state === 'error' || feedback.state === 'rejection' ? 'alert' : 'status'}
      aria-live="polite"
    >
      <span className="feedback__icon" aria-hidden="true">
        {pending ? <i className="spinner" /> : icon}
      </span>
      <div className="feedback__body">
        <strong>{feedback.title}</strong>
        <p>{feedback.detail}</p>
        {feedback.correlationId && (
          <small className="feedback__correlation">
            X-Correlation-ID: <code>{feedback.correlationId}</code>
          </small>
        )}
        {(retryAvailable || canCancel) && (
          <div className="feedback__controls">
            {retryAvailable && !pending && (
              <button className="button button--small button--secondary" type="button" onClick={onRetry}>
                Reintentar
              </button>
            )}
            {canCancel && pending && (
              <button className="button button--small button--quiet" type="button" onClick={onCancel}>
                Cancelar consulta
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

function FareScreen() {
  const [vehicle, setVehicle] = useState<'auto' | 'moto'>('auto')
  const [distance, setDistance] = useState('8')
  const [duration, setDuration] = useState('20')
  const [estimate, setEstimate] = useState<FareEstimate | null>(null)
  const action = useActionRunner()

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const body = {
      tipo_vehiculo: vehicle,
      distancia_km: Number(distance),
      duracion_estimada_min: Number(duration),
    }

    action.run({
      title: 'Calculando estimación',
      successDetail: 'La estimación está lista. El total puede variar al finalizar el viaje.',
      cancellable: true,
      retryable: true,
      execute: (signal, key) => estimateFare(body, signal, key),
      onSuccess: setEstimate,
    })
  }

  return (
    <>
      <div className="content-grid content-grid--wide">
        <form className="card" onSubmit={submit}>
          <CardHeading icon="A" title="Datos del recorrido" description="La estimación se calcula en pesos argentinos." />
          <div className="form-fields">
            <Field label="Tipo de vehículo">
              <select value={vehicle} onChange={(event) => setVehicle(event.target.value as 'auto' | 'moto')} disabled={action.pending}>
                <option value="auto">Auto</option>
                <option value="moto">Moto</option>
              </select>
            </Field>
            <div className="field-row">
              <Field label="Distancia" hint="En kilómetros">
                <input
                  type="number"
                  min="0.1"
                  step="0.1"
                  value={distance}
                  onChange={(event) => setDistance(event.target.value)}
                  required
                  disabled={action.pending}
                />
              </Field>
              <Field label="Duración" hint="En minutos">
                <input
                  type="number"
                  min="0.1"
                  step="0.1"
                  value={duration}
                  onChange={(event) => setDuration(event.target.value)}
                  required
                  disabled={action.pending}
                />
              </Field>
            </div>
          </div>
          <div className="form-actions">
            <button className="button button--primary" type="submit" disabled={action.pending}>
              {action.pending && <i className="spinner" />}
              {action.pending ? 'Calculando' : 'Calcular estimación'}
            </button>
          </div>
          <FeedbackPanel {...action} onRetry={action.retry} onCancel={action.cancel} />
        </form>

        <aside className="card result-card" aria-live="polite">
          <span className="eyebrow">Tu estimación</span>
          {estimate ? (
            <>
              <p className="result-total">{formatCurrency(estimate.desglose.total)}</p>
              <span className="result-caption">Precio estimado · {estimate.moneda}</span>
              <div className="breakdown">
                <BreakdownRow label="Tarifa base" value={estimate.desglose.tarifa_base} />
                <BreakdownRow label="Por distancia" value={estimate.desglose.cargo_distancia} />
                <BreakdownRow label="Por tiempo" value={estimate.desglose.cargo_tiempo} />
                <BreakdownRow label="Demanda" value={estimate.desglose.multiplicador_demanda} suffix="×" />
              </div>
            </>
          ) : (
            <div className="empty-state">Completá los datos del recorrido para ver el precio estimado.</div>
          )}
        </aside>
      </div>
      <p className="page-footnote">La estimación no reserva el viaje y puede variar según las condiciones al momento del recorrido.</p>
    </>
  )
}

function PaymentMethodsScreen({ clientId, setClientId }: { clientId: string; setClientId: (value: string) => void }) {
  const [methods, setMethods] = useState<PaymentMethod[] | null>(null)
  const [kind, setKind] = useState<PaymentMethodType>('tarjeta')
  const [alias, setAlias] = useState('')
  const [token, setToken] = useState('')
  const [lastFour, setLastFour] = useState('')
  const [isDefault, setIsDefault] = useState(false)
  const [editId, setEditId] = useState<string | null>(null)
  const [editAlias, setEditAlias] = useState('')
  const [removeId, setRemoveId] = useState<string | null>(null)
  const action = useActionRunner()

  function loadMethods(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    action.run({
      title: 'Consultando medios de pago',
      successDetail: 'La lista de medios de pago se actualizó.',
      cancellable: true,
      retryable: true,
      execute: (signal, key) => getPaymentMethods(clientId.trim(), signal, key),
      onSuccess: setMethods,
    })
  }

  function addMethod(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const body = {
      cliente_id: clientId.trim(),
      tipo: kind,
      ...(kind !== 'efectivo' ? { token_pasarela: token.trim() } : {}),
      ...(kind === 'tarjeta' ? { ultimos_4: lastFour } : {}),
      alias: alias.trim(),
      predeterminado: isDefault,
    }
    action.run({
      title: 'Registrando medio de pago',
      successDetail: 'El medio de pago se registró correctamente.',
      retryable: false,
      execute: (_signal, key) => registerPaymentMethod(body, key),
      onSuccess: (created) => {
        setMethods((current) => current
          ? [
              created,
              ...current
                .filter((method) => method.id !== created.id)
                .map((method) => created.predeterminado ? { ...method, predeterminado: false } : method),
            ]
          : [created])
        setAlias('')
        setToken('')
        setLastFour('')
        setIsDefault(false)
      },
    })
  }

  function saveAlias(event: FormEvent<HTMLFormElement>, methodId: string) {
    event.preventDefault()
    const nextAlias = editAlias.trim()
    if (!nextAlias) return

    action.run({
      title: 'Actualizando alias',
      successDetail: 'El alias se actualizó correctamente.',
      retryable: true,
      execute: (_signal, key) => updatePaymentMethod(methodId, { alias: nextAlias }, key),
      onSuccess: (updated) => {
        setMethods((current) => current?.map((method) => method.id === updated.id ? updated : method) ?? null)
        setEditId(null)
        setEditAlias('')
      },
    })
  }

  function makeDefault(methodId: string) {
    action.run({
      title: 'Actualizando medio predeterminado',
      successDetail: 'El medio predeterminado se actualizó.',
      retryable: true,
      execute: (_signal, key) => updatePaymentMethod(methodId, { predeterminado: true }, key),
      onSuccess: (updated) => {
        setMethods((current) => current?.map((method) => ({
          ...method,
          predeterminado: method.id === updated.id,
        })) ?? null)
      },
    })
  }

  function deleteMethod(methodId: string) {
    action.run({
      title: 'Dando de baja el medio de pago',
      successDetail: 'El medio de pago se dio de baja.',
      retryable: false,
      execute: (_signal, key) => removePaymentMethod(methodId, key),
      onSuccess: () => {
        setMethods((current) => current?.filter((method) => method.id !== methodId) ?? null)
        setRemoveId(null)
      },
    })
  }

  return (
    <>
      <form className="card identity-card" onSubmit={loadMethods}>
        <CardHeading icon="ID" title="Identificá al cliente" description="En una integración OIDC, este dato se obtiene de la sesión." />
        <div className="identity-row">
          <Field label="ID de cliente">
            <input
              value={clientId}
              onChange={(event) => setClientId(event.target.value)}
              placeholder="UUID del cliente"
              pattern="[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
              title="Ingresá un UUID de 36 caracteres."
              required
              autoComplete="off"
              disabled={action.pending}
            />
          </Field>
          <button className="button button--secondary" type="submit" disabled={action.pending}>
            {action.pending && <i className="spinner" />}
            Consultar medios
          </button>
        </div>
        <FeedbackPanel {...action} onRetry={action.retry} onCancel={action.cancel} />
      </form>

      <div className="content-grid content-grid--wide section-gap">
        <section className="card">
          <CardHeading icon="▣" title="Medios guardados" description="Los tokens de la pasarela no se muestran." />
          {methods === null ? (
            <div className="empty-state">Consultá por identificador para ver los medios guardados.</div>
          ) : methods.length === 0 ? (
            <div className="empty-state">No hay medios registrados para este cliente.</div>
          ) : (
            <ul className="method-list">
              {methods.map((method) => (
                <li className="method-item" key={method.id}>
                  <span className={`method-icon method-icon--${method.tipo}`} aria-hidden="true">
                    {method.tipo === 'tarjeta' ? '▰' : method.tipo === 'billetera_virtual' ? '◈' : '$'}
                  </span>
                  <div className="method-copy">
                    {editId === method.id ? (
                      <form className="edit-alias" onSubmit={(event) => saveAlias(event, method.id)}>
                        <input
                          aria-label="Nuevo alias"
                          value={editAlias}
                          onChange={(event) => setEditAlias(event.target.value)}
                          maxLength={50}
                          required
                          disabled={action.pending}
                        />
                        <button className="button button--small button--secondary" type="submit" disabled={action.pending}>Guardar</button>
                        <button className="button button--small button--quiet" type="button" onClick={() => setEditId(null)}>Cancelar</button>
                      </form>
                    ) : (
                      <>
                        <strong>{method.alias || paymentTypeLabel(method.tipo)}</strong>
                        <small>
                          {paymentTypeLabel(method.tipo)}
                          {method.ultimos_4 ? ` ···· ${method.ultimos_4}` : ''}
                        </small>
                      </>
                    )}
                    {removeId === method.id && (
                      <span className="remove-confirm">¿Dar de baja este medio?</span>
                    )}
                  </div>
                  <div className="method-actions">
                    {method.predeterminado ? (
                      <span className="default-badge">Predeterminado</span>
                    ) : (
                      <button
                        className="button button--small button--secondary"
                        type="button"
                        onClick={() => makeDefault(method.id)}
                        disabled={action.pending || editId === method.id}
                      >
                        Predeterminar
                      </button>
                    )}
                    {removeId === method.id ? (
                      <>
                        <button className="button button--small button--danger" type="button" onClick={() => deleteMethod(method.id)} disabled={action.pending}>Confirmar baja</button>
                        <button className="button button--small button--quiet" type="button" onClick={() => setRemoveId(null)} disabled={action.pending}>Cancelar</button>
                      </>
                    ) : (
                      <>
                        <button
                          className="button button--small button--quiet"
                          type="button"
                          onClick={() => {
                            setEditId(method.id)
                            setEditAlias(method.alias ?? '')
                          }}
                          disabled={action.pending || editId !== null}
                        >
                          Editar alias
                        </button>
                        <button className="button button--small button--danger" type="button" onClick={() => setRemoveId(method.id)} disabled={action.pending}>Dar de baja</button>
                      </>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>

        <form className="card" onSubmit={addMethod}>
          <CardHeading icon="+" title="Agregar un medio" description="Para tarjetas y billeteras, usá el token de la pasarela." />
          <div className="form-fields">
            <Field label="Tipo de medio">
              <select value={kind} onChange={(event) => setKind(event.target.value as PaymentMethodType)} disabled={action.pending}>
                <option value="tarjeta">Tarjeta</option>
                <option value="billetera_virtual">Billetera virtual</option>
                <option value="efectivo">Efectivo</option>
              </select>
            </Field>
            <Field label="Alias">
              <input value={alias} onChange={(event) => setAlias(event.target.value)} maxLength={50} placeholder="Ej.: Visa personal" required disabled={action.pending} />
            </Field>
            {kind !== 'efectivo' && (
              <Field label="Token de pasarela" hint="No ingreses el número completo de la tarjeta.">
                <input value={token} onChange={(event) => setToken(event.target.value)} maxLength={255} required disabled={action.pending} />
              </Field>
            )}
            {kind === 'tarjeta' && (
              <Field label="Últimos 4 dígitos">
                <input
                  value={lastFour}
                  onChange={(event) => setLastFour(event.target.value.replace(/\D/g, '').slice(0, 4))}
                  inputMode="numeric"
                  pattern="\d{4}"
                  maxLength={4}
                  placeholder="1234"
                  required
                  disabled={action.pending}
                />
              </Field>
            )}
            <label className="checkbox-field">
              <input type="checkbox" checked={isDefault} onChange={(event) => setIsDefault(event.target.checked)} disabled={action.pending} />
              <span>Usar como medio predeterminado</span>
            </label>
          </div>
          <div className="form-actions">
            <button className="button button--primary" type="submit" disabled={action.pending || !clientId.trim()}>
              {action.pending && <i className="spinner" />}
              Guardar medio
            </button>
          </div>
          {!clientId.trim() && <p className="inline-hint">Primero ingresá y consultá un ID de cliente.</p>}
        </form>
      </div>
    </>
  )
}

function PaymentsScreen({ clientId, setClientId }: { clientId: string; setClientId: (value: string) => void }) {
  const [payments, setPayments] = useState<Payment[] | null>(null)
  const action = useActionRunner()

  function loadPayments(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    action.run({
      title: 'Consultando pagos',
      successDetail: 'La lista de pagos se actualizó.',
      cancellable: true,
      retryable: true,
      execute: (signal, key) => getPayments(clientId.trim(), signal, key),
      onSuccess: setPayments,
    })
  }

  return (
    <>
      <form className="card identity-card" onSubmit={loadPayments}>
        <CardHeading icon="ID" title="Filtrar por cliente" description="Consultá pagos del cliente ingresado." />
        <div className="identity-row">
          <Field label="ID de cliente">
            <input
              value={clientId}
              onChange={(event) => setClientId(event.target.value)}
              placeholder="UUID del cliente"
              pattern="[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
              title="Ingresá un UUID de 36 caracteres."
              required
              autoComplete="off"
              disabled={action.pending}
            />
          </Field>
          <button className="button button--primary" type="submit" disabled={action.pending}>
            {action.pending && <i className="spinner" />}
            Ver pagos
          </button>
        </div>
        <FeedbackPanel {...action} onRetry={action.retry} onCancel={action.cancel} />
      </form>

      <section className="card section-gap">
        <CardHeading icon="↗" title="Actividad de pagos" description="Pagos de viajes y cargos asociados a este cliente." />
        {payments === null ? (
          <div className="empty-state">Ingresá un ID de cliente para consultar sus pagos.</div>
        ) : payments.length === 0 ? (
          <div className="empty-state">No hay pagos para mostrar.</div>
        ) : (
          <ul className="payment-list">
            {payments.map((payment) => (
              <li className="payment-item" key={payment.id}>
                <div className="payment-copy">
                  <strong>{payment.concepto === 'viaje' ? 'Pago de viaje' : 'Cargo por cancelación'}</strong>
                  <small>
                    {payment.viaje_id ? `Viaje ${shortId(payment.viaje_id)}` : `Pago ${shortId(payment.id)}`}
                    {' · '}
                    {payment.metodo ? paymentTypeLabel(payment.metodo) : 'Método no especificado'}
                    {' · '}
                    {formatDate(payment.creado_en)}
                  </small>
                </div>
                <span className={`status-badge status-badge--${payment.estado}`}>{statusLabel(payment.estado)}</span>
                <strong className="payment-amount">{formatCurrency(payment.monto)}</strong>
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  )
}

function DriverScreen({ driverId, setDriverId }: { driverId: string; setDriverId: (value: string) => void }) {
  const [balance, setBalance] = useState<Balance | null>(null)
  const [settlements, setSettlements] = useState<Settlement[] | null>(null)
  const action = useActionRunner()

  function loadDashboard(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const id = driverId.trim()
    action.run({
      title: 'Consultando saldo y liquidaciones',
      successDetail: 'El saldo y las liquidaciones se actualizaron.',
      cancellable: true,
      retryable: true,
      execute: async (signal, key) => {
        const [nextBalance, nextSettlements] = await Promise.all([
          getBalance(id, signal, key),
          getSettlements(id, signal, key),
        ])
        return { balance: nextBalance, settlements: nextSettlements }
      },
      onSuccess: (result) => {
        setBalance(result.balance)
        setSettlements(result.settlements)
      },
    })
  }

  return (
    <>
      <form className="card identity-card" onSubmit={loadDashboard}>
        <CardHeading icon="ID" title="Identificá al beneficiario" description="En producción, la identidad se deriva del usuario autenticado." />
        <div className="identity-row">
          <Field label="ID de conductor / beneficiario">
            <input
              value={driverId}
              onChange={(event) => setDriverId(event.target.value)}
              placeholder="UUID del beneficiario"
              pattern="[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
              title="Ingresá un UUID de 36 caracteres."
              required
              autoComplete="off"
              disabled={action.pending}
            />
          </Field>
          <button className="button button--primary" type="submit" disabled={action.pending}>
            {action.pending && <i className="spinner" />}
            Consultar finanzas
          </button>
        </div>
        <FeedbackPanel {...action} onRetry={action.retry} onCancel={action.cancel} />
      </form>

      <div className="section-gap">
        {balance ? (
          <div className="balance-grid" aria-label="Resumen de saldo">
            <BalanceCard label="Pendiente de liquidar" value={balance.saldo_pendiente_liquidar} />
            <BalanceCard label="Liquidado pendiente de transferir" value={balance.liquidado_pendiente_transferir} />
            <BalanceCard label="Total transferido" value={balance.total_transferido} />
          </div>
        ) : (
          <section className="card">
            <CardHeading icon="$" title="Resumen de saldo" description="Pendiente, liquidado y transferido." />
            <div className="empty-state">Consultá un beneficiario para ver el saldo.</div>
          </section>
        )}

        <section className="card">
          <CardHeading icon="▦" title="Liquidaciones" description="Períodos, importes y estado de cada liquidación." />
          {settlements === null ? (
            <div className="empty-state">Las liquidaciones aparecerán después de consultar un beneficiario.</div>
          ) : settlements.length === 0 ? (
            <div className="empty-state">No hay liquidaciones registradas para este beneficiario.</div>
          ) : (
            <ul className="settlement-list">
              {settlements.map((settlement) => (
                <li className="settlement-card" key={settlement.id}>
                  <div className="settlement-card__top">
                    <div>
                      <span className="eyebrow">Período</span>
                      <h3>{formatDate(settlement.periodo_desde)} — {formatDate(settlement.periodo_hasta)}</h3>
                      <p>{settlement.pago_ids.length} pagos incluidos</p>
                    </div>
                    <span className={`status-badge status-badge--${settlement.estado}`}>{statusLabel(settlement.estado)}</span>
                  </div>
                  <div className="settlement-amounts">
                    <div><span>Bruto</span><strong>{formatCurrency(settlement.monto_bruto)}</strong></div>
                    <div><span>Comisión</span><strong>− {formatCurrency(settlement.comision_plataforma)}</strong></div>
                    <div className="net-amount"><span>Neto</span><strong>{formatCurrency(settlement.monto_neto)}</strong></div>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </>
  )
}

function BalanceCard({ label, value }: { label: string; value: number }) {
  return (
    <article className="balance-card">
      <span>{label}</span>
      <strong>{formatCurrency(value)}</strong>
    </article>
  )
}

function App() {
  const [section, setSection] = useState<SectionId>('fare')
  const [clientId, setClientId] = useState('')
  const [driverId, setDriverId] = useState('')
  const apiUrl = import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000'

  return (
    <div className="app-shell">
      <header className="topbar">
        <a className="brand" href="#inicio" aria-label="M7, inicio">
          <span className="brand-mark">m7</span>
          <span className="brand-copy">
            <strong>finanzas de viaje</strong>
            <small>Módulo 7</small>
          </span>
        </a>
        <span className="api-indicator" title={`API configurada en ${apiUrl}`}>
          <i aria-hidden="true" />
          API M7 · entorno de demostración
        </span>
      </header>

      <div className="workspace" id="inicio">
        <aside className="sidebar">
          <div>
            <p className="side-label">Tu espacio</p>
            <nav className="side-nav" aria-label="Secciones principales">
              {navigation.map((item) => (
                <button
                  className="nav-button"
                  key={item.id}
                  type="button"
                  aria-current={section === item.id ? 'page' : undefined}
                  onClick={() => setSection(item.id)}
                >
                  <span className="nav-number">{item.number}</span>
                  <span className="nav-copy">
                    <strong>{item.label}</strong>
                    <small>{item.caption}</small>
                  </span>
                </button>
              ))}
            </nav>
          </div>
          <div className="sidebar-note">
            <strong>Acceso de demostración</strong>
            Los identificadores se ingresan manualmente. En producción, integrá Keycloak y asociá los recursos al usuario autenticado.
          </div>
        </aside>

        <main className="main-panel">
          <SectionHeading section={section} />
          {section === 'fare' && <FareScreen />}
          {section === 'methods' && <PaymentMethodsScreen clientId={clientId} setClientId={setClientId} />}
          {section === 'payments' && <PaymentsScreen clientId={clientId} setClientId={setClientId} />}
          {section === 'driver' && <DriverScreen driverId={driverId} setDriverId={setDriverId} />}
          <footer className="page-footer">
            <span>Una experiencia financiera más clara, viaje a viaje.</span>
            <a href={`${apiUrl.replace(/\/+$/, '')}/docs`} target="_blank" rel="noreferrer">
              Documentación API <span aria-hidden="true">↗</span>
            </a>
          </footer>
        </main>
      </div>
    </div>
  )
}

function BreakdownRow({ label, value, suffix }: { label: string; value: number; suffix?: string }) {
  return (
    <div className="breakdown-row">
      <span>{label}</span>
      <strong>{suffix ? `${value}${suffix}` : formatCurrency(value)}</strong>
    </div>
  )
}

function paymentTypeLabel(type: PaymentMethodType | null) {
  if (type === 'billetera_virtual') return 'Billetera virtual'
  if (type === 'efectivo') return 'Efectivo'
  if (type === 'tarjeta') return 'Tarjeta'
  return 'No especificado'
}

function statusLabel(status: Payment['estado'] | Settlement['estado']) {
  const labels: Record<string, string> = {
    pendiente: 'Pendiente',
    aprobado: 'Aprobado',
    rechazado: 'Rechazado',
    reembolsado: 'Reembolsado',
    reembolsado_parcial: 'Reembolso parcial',
    transferida: 'Transferida',
    anulada: 'Anulada',
  }
  return labels[status] ?? status
}

function formatCurrency(value: number) {
  return new Intl.NumberFormat('es-AR', {
    style: 'currency',
    currency: 'ARS',
    maximumFractionDigits: 2,
  }).format(value)
}

function formatDate(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime())
    ? value
    : new Intl.DateTimeFormat('es-AR', { dateStyle: 'medium' }).format(date)
}

function shortId(value: string) {
  return value.length > 14 ? `${value.slice(0, 8)}…${value.slice(-4)}` : value
}

export default App
