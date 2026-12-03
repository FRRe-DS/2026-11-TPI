import { useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import {
  confirmTransfer,
  createSettlement,
  estimateFare,
  getActiveRules,
  getBalance,
  getPaymentMethods,
  getPayments,
  getSettlements,
  registerPaymentMethod,
  removePaymentMethod,
  setAuthSession,
  updatePaymentMethod,
  voidSettlement,
  type AuthSession,
  type Balance,
  type FareEstimate,
  type FareRule,
  type Payment,
  type PaymentMethod,
  type PaymentMethodType,
  type Settlement,
} from './api'
import { setServerMode, useOperaciones, type Operaciones, type ServerMode } from './operaciones'
import MercadoPagoCardBrick, { type TarjetaTokenizada } from './components/MercadoPagoCardBrick'
import { aliasTarjetaMp, mpPayerEmail, mpPublicKey } from './mercadopago'
import './App.css'

/* ---------- datos fijos de la demo ---------- */

type Role = 'cliente' | 'conductor' | 'operador'
type AccountId = Role | 'sin_sesion'
type View = 'estimar' | 'medios' | 'pagos' | 'saldo' | 'liqs'
type IconName = keyof typeof ICONS

// Identidades de demostración vinculadas a los usuarios reales de Keycloak en
// realm-config/ds-2026-realm.json (cliente-e2e, conductor-e2e y operador-e2e).
const CLIENTE_ID = '11111111-1111-4111-8111-111111111111'
const CONDS: { id: string; name: string }[] = [
  { id: '22222222-2222-4222-8222-222222222222', name: 'conductor1 · Juan Pérez' },
  { id: '44444444-4444-4444-8444-444444444444', name: 'conductor2 · Ana Gómez' },
]
const ACCOUNTS: [AccountId, string, string][] = [
  ['cliente', 'cliente1', 'Cliente · JWT Keycloak'],
  ['conductor', 'conductor1', 'Conductor · JWT Keycloak'],
  ['operador', 'operador1', 'Operador · JWT Keycloak'],
  ['sin_sesion', 'Sin sesión', 'Sin token · Probar 401'],
]
const roleFromAccount = (a: AccountId): Role => (a === 'sin_sesion' ? 'cliente' : a)
const authFromAccount = (a: AccountId): AuthSession => (a === 'sin_sesion' ? 'none' : a)
const MODES: [ServerMode, string, string, IconName, string, string][] = [
  ['normal', 'Normal', 'Todo responde bien', 'check', 'var(--accSoft)', 'var(--acc)'],
  ['rechazo', 'Rechazo', 'Regla de negocio, 4xx', 'alert', 'var(--warnBg)', 'var(--warn)'],
  ['falla', 'Falla temporal', '503, Reintentar lo recupera', 'retry', 'var(--errBg)', 'var(--err)'],
]
const NAV: Record<Role, [View, string, IconName][]> = {
  cliente: [['estimar', 'Estimar viaje', 'calc'], ['medios', 'Medios de pago', 'card'], ['pagos', 'Mis pagos', 'list']],
  conductor: [['saldo', 'Mi saldo', 'wallet'], ['liqs', 'Liquidaciones', 'doc']],
  operador: [['liqs', 'Liquidaciones', 'doc'], ['saldo', 'Saldos', 'wallet']],
}
const TITLES: Record<View, string> = { estimar: 'Estimar viaje', medios: 'Medios de pago', pagos: 'Mis pagos', saldo: 'Saldo', liqs: 'Liquidaciones' }
const EST: Record<string, string> = { pendiente: 'pend', aprobado: 'ok', rechazado: 'bad', reembolsado: 'neu', reembolsado_parcial: 'neu', transferida: 'ok', anulada: 'neu' }
const ESTX: Record<string, string> = { pendiente: 'Pendiente', aprobado: 'Aprobado', rechazado: 'Rechazado', reembolsado: 'Reembolsado', reembolsado_parcial: 'Reembolso parcial', transferida: 'Transferida', anulada: 'Anulada' }
const TIPO: Record<PaymentMethodType, [string, IconName]> = { tarjeta: ['Tarjeta', 'card'], billetera_virtual: ['Billetera virtual', 'wallet'], efectivo: ['Efectivo', 'cash'] }
const COLS = ['var(--acc)', '#7FAE92', '#BCD3C4']

/* ---------- utilidades ---------- */

const ars = (n: number) => new Intl.NumberFormat('es-AR', { style: 'currency', currency: 'ARS', maximumFractionDigits: 0 }).format(Math.round(n))
const pn = (v: string) => parseFloat(v.replace(',', '.'))
const shortDate = (s: string) => {
  const d = new Date(s.length === 10 ? `${s}T12:00` : s)
  return Number.isNaN(d.getTime()) ? s : d.toLocaleDateString('es-AR', { day: 'numeric', month: 'short' })
}
const shortId = (s: string) => s.slice(0, 8)
const isoDay = (d: Date) => d.toISOString().slice(0, 10)

const ICONS = {
  calc: <path d="M5 3h14v18H5zM8 7h8M8 12h2M12 12h2M16 12h0M8 16h2M12 16h2" />,
  card: <><rect x="2.5" y="5" width="19" height="14" rx="3" /><path d="M2.5 10h19M7 15h4" /></>,
  list: <path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01" />,
  wallet: <path d="M3 7.5A2.5 2.5 0 0 1 5.5 5H18v3M3 7.5V17a2 2 0 0 0 2 2h15V9H5.5A2.5 2.5 0 0 1 3 7.5M16 14h.01" />,
  cash: <><rect x="2.5" y="6" width="19" height="12" rx="2" /><circle cx="12" cy="12" r="2.5" /><path d="M6 12h.01M18 12h.01" /></>,
  doc: <path d="M7 3h7l5 5v13H7zM14 3v5h5M10 13h6M10 17h6" />,
  car: <><path d="M5 16V11l2-5h10l2 5v5M3 16h18v3H3zM7.5 16.5h.01M16.5 16.5h.01" /><path d="M5 11h14" /></>,
  moto: <><circle cx="6" cy="16" r="3" /><circle cx="18" cy="16" r="3" /><path d="M6 16l4-6h5l3 6M10 10l-1-3H7M15 10l1-3h2" /></>,
  alert: <><circle cx="12" cy="12" r="9" /><path d="M12 7.5v5.5M12 16.5h.01" /></>,
  retry: <path d="M3 12a9 9 0 0 1 15.5-6.2L21 8M21 3v5h-5" />,
  plus: <path d="M12 5v14M5 12h14" />,
  check: <path d="M20 6 9 17l-5-5" />,
  chevron: <path d="m7 15 5-5 5 5" />,
  menu: <path d="M4 7h16M4 12h16M4 17h16" />,
}

function Ic({ n, s = 22 }: { n: IconName; s?: number }) {
  return (
    <svg width={s} height={s} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {ICONS[n]}
    </svg>
  )
}

function useCountUp(target: number | null) {
  const [value, setValue] = useState(target ?? 0)
  const from = useRef(target ?? 0)
  useEffect(() => {
    if (target === null) return
    const start = from.current
    from.current = target
    if (start === target || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
      setValue(target)
      return
    }
    const t0 = performance.now()
    let raf = 0
    const step = (t: number) => {
      const k = Math.min(1, (t - t0) / 380)
      setValue(start + (target - start) * (1 - Math.pow(1 - k, 3)))
      if (k < 1) raf = requestAnimationFrame(step)
    }
    raf = requestAnimationFrame(step)
    return () => cancelAnimationFrame(raf)
  }, [target])
  return value
}

type ToastFn = (msg: string, undo?: () => void) => void
type Ctx = { ops: Operaciones; toast: ToastFn; role: Role; condId: string; setCondId: (id: string) => void }

/* ---------- piezas compartidas ---------- */

function OpBox({ id, ops }: { id: string; ops: Operaciones }) {
  const b = ops.ops[id]
  if (!b) return null
  if (b.phase === 'load') {
    return (
      <div className="state load" role="status">
        <div className="spin" />
        <b>{b.spec.wait}</b>
        {b.retry && <span className="note">Reintento con la misma Idempotency-Key</span>}
        {b.spec.cancellable && <button className="btn sec" type="button" onClick={() => ops.cancel(id)}>Cancelar</button>}
      </div>
    )
  }
  if (b.phase === 'cancel') {
    return (
      <div className="state can" role="status">
        <h3>Operación cancelada</h3>
        <p>No se envió ningún cambio. Tus datos siguen cargados.</p>
        <div className="acts"><button className="btn sec" type="button" onClick={() => ops.close(id)}>Entendido</button></div>
      </div>
    )
  }
  const p = b.error
  const isErr = b.phase === 'err'
  const copy = () => {
    if (p.correlationId) void navigator.clipboard?.writeText(p.correlationId)
  }
  return (
    <div className={`state ${isErr ? 'err' : 'rej'}`} role="alert">
      <h3><Ic n="alert" />{p.title}</h3>
      <p>{p.detail}</p>
      <div className="meta">
        <span>Estado</span><code>{p.status || 'sin conexión'}</code>
        <span>Recurso</span><code>{b.spec.method} {b.spec.path}</code>
        {p.correlationId && <><span>X-Request-Id</span><code>{p.correlationId}</code></>}
        {isErr && <><span>Idempotency-Key</span><code>{b.key}</code></>}
      </div>
      <div className="acts">
        {isErr
          ? <button className="btn pri" type="button" onClick={() => ops.retry(id)}><Ic n="retry" s={18} />Reintentar</button>
          : <button className="btn sec" type="button" onClick={() => ops.close(id)}>Corregir datos</button>}
        {p.correlationId && <button className="btn ghost" type="button" onClick={copy}>Copiar ID</button>}
      </div>
      {isErr && <p className="note">Al reintentar se reenvía el mismo pedido con la misma clave, así nunca se duplica.</p>}
    </div>
  )
}

function Modal({ onClose, children, className }: { onClose: () => void; children: ReactNode; className?: string }) {
  const ref = useRef<HTMLDialogElement>(null)
  // Último tamaño conocido del modal. Lo actualiza un ResizeObserver, que corre después del
  // layout: al cambiar `className` todavía guarda el tamaño anterior (o el de mitad de animación).
  const tam = useRef<{ w: number; h: number } | null>(null)
  useEffect(() => {
    const d = ref.current
    if (d && !d.open) d.showModal()
    if (!d) return
    const ro = new ResizeObserver(() => {
      const r = d.getBoundingClientRect()
      tam.current = { w: r.width, h: r.height }
    })
    ro.observe(d)
    return () => ro.disconnect()
  }, [])
  // Al pasar de angosto a ancho (o al revés) el modal se estira o se encoge desde el centro
  // en lugar de saltar de tamaño, y el contenido nuevo aparece con un fundido.
  useLayoutEffect(() => {
    const d = ref.current
    const antes = tam.current
    if (!d || !antes || !d.open || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    const r = d.getBoundingClientRect()
    if (Math.abs(r.width - antes.w) < 2 && Math.abs(r.height - antes.h) < 2) return
    const easing = 'cubic-bezier(.22, 1, .36, 1)'
    d.getAnimations().forEach((a) => a.cancel())
    d.animate(
      [{ width: `${antes.w}px`, height: `${antes.h}px`, overflow: 'hidden' }, { width: `${r.width}px`, height: `${r.height}px`, overflow: 'hidden' }],
      { duration: 420, easing },
    )
    d.firstElementChild?.animate(
      [{ opacity: 0, filter: 'blur(4px)', transform: 'scale(.985)' }, { opacity: 1, filter: 'blur(0)', transform: 'none' }],
      { duration: 320, delay: 90, easing, fill: 'backwards' },
    )
  }, [className])
  return <dialog ref={ref} className={className} onClose={onClose} onCancel={onClose}>{children}</dialog>
}

function Confirm({ title, text, ok, onOk, onClose }: { title: string; text: string; ok: string; onOk: () => void; onClose: (cancelled: boolean) => void }) {
  return (
    <Modal onClose={() => onClose(true)}>
      <form method="dialog" onSubmit={(e) => { e.preventDefault(); onOk(); onClose(false) }}>
        <h2>{title}</h2>
        <p style={{ margin: 0 }}>{text}</p>
        <div className="acts" style={{ justifyContent: 'flex-end' }}>
          <button className="btn sec" type="button" onClick={() => onClose(true)}>Cancelar</button>
          <button className="btn dan" type="submit">{ok}</button>
        </div>
      </form>
    </Modal>
  )
}

function Head({ title, text, action }: { title: string; text: ReactNode; action?: ReactNode }) {
  return (
    <div className="head" style={action ? { display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', gap: 16, flexWrap: 'wrap' } : undefined}>
      <div><h1>{title}</h1><p>{text}</p></div>
      {action}
    </div>
  )
}

/* ---------- Estimar viaje ---------- */

type EstResult = { fare: FareEstimate; veh: 'auto' | 'moto'; km: number; min: number; rule?: FareRule }

const FREC: [string, string, string][] = [
  ['Centro → Terminal', '4.2', '12'],
  ['Costanera → UTN', '3.1', '10'],
  ['Centro → Aeropuerto', '11.5', '22'],
]

function Estimar({ ops }: Ctx) {
  const [veh, setVeh] = useState<'auto' | 'moto'>('auto')
  const [km, setKm] = useState('6.4')
  const [min, setMin] = useState('15')
  const [preset, setPreset] = useState<string | null>(null)
  const [rules, setRules] = useState<Partial<Record<'auto' | 'moto', FareRule>>>({})
  const [res, setRes] = useState<EstResult | null>(null)
  const total = useCountUp(res ? res.fare.desglose.total : null)

  useEffect(() => {
    const c = new AbortController()
    getActiveRules(c.signal)
      .then((items) => setRules(Object.fromEntries(items.map((r) => [r.tipo_vehiculo, r]))))
      .catch(() => undefined)
    return () => c.abort()
  }, [])

  const ok = pn(km) > 0 && pn(km) <= 200 && pn(min) > 0 && pn(min) <= 300
  const clean = (v: string) => v.replace(',', '.').replace(/[^\d.]/g, '')

  function runEstimate(distKm: number, durMin: number, tipoVeh: 'auto' | 'moto' = veh) {
    const body = { tipo_vehiculo: tipoVeh, distancia_km: distKm, duracion_estimada_min: durMin }
    ops.run('est', {
      op: 'estimar', method: 'POST', path: '/api/v1/tarifas/estimaciones', wait: 'Calculando el precio…', cancellable: true,
      execute: (signal, key) => estimateFare(body, signal, key),
      onOk: (fare) => setRes({ fare, veh: tipoVeh, km: body.distancia_km, min: body.duracion_estimada_min, rule: rules[tipoVeh] }),
    })
  }

  function submit(e: FormEvent) {
    e.preventDefault()
    if (!ok) return
    runEstimate(pn(km), pn(min))
  }

  function pickPreset(name: string, nextKm: string, nextMin: string) {
    setPreset(name)
    setKm(nextKm)
    setMin(nextMin)
    runEstimate(pn(nextKm), pn(nextMin))
  }

  let right: ReactNode
  if (ops.ops.est) right = <OpBox id="est" ops={ops} />
  else if (res) {
    const d = res.fare.desglose
    const parts = [d.tarifa_base, d.cargo_distancia, d.cargo_tiempo]
    const sum = parts.reduce((a, v) => a + v, 0) || 1
    const minima = d.total > sum * d.multiplicador_demanda + 0.5
    right = (
      <>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span style={{ color: 'var(--mute)' }}>{res.veh === 'auto' ? 'Auto' : 'Moto'} · {res.km} km · {res.min} min</span>
          <span className="pill ok">Tarifa vigente</span>
        </div>
        <div className="fig-n pop" style={{ fontSize: 'clamp(44px,5vw,60px)' }}>{ars(total)}</div>
        <div className="bar" aria-hidden="true">
          {parts.map((v, i) => <i key={i} style={{ width: `${(v / sum * 100).toFixed(1)}%`, background: COLS[i] }} />)}
        </div>
        <div className="legend">
          {['Base', 'Distancia', 'Tiempo'].map((n, i) => <span key={n}><i style={{ background: COLS[i] }} />{n}</span>)}
        </div>
        <div className="lines" style={{ borderTop: '1px solid var(--line)' }}>
          <div><span>Tarifa base</span><span className="num">{ars(d.tarifa_base)}</span></div>
          <div><span>Distancia ({res.km} km{res.rule ? ` × ${ars(res.rule.precio_por_km)}` : ''})</span><span className="num">{ars(d.cargo_distancia)}</span></div>
          <div><span>Tiempo ({res.min} min{res.rule ? ` × ${ars(res.rule.precio_por_minuto)}` : ''})</span><span className="num">{ars(d.cargo_tiempo)}</span></div>
          {d.multiplicador_demanda !== 1 && <div><span>Demanda</span><span className="num">×{d.multiplicador_demanda}</span></div>}
          {minima && <div><span>Se aplica la tarifa mínima</span><span className="num">{ars(d.total)}</span></div>}
        </div>
      </>
    )
  } else right = <div className="empty" style={{ margin: 'auto' }}>Completá los datos y tocá <b>Calcular precio</b>.</div>

  return (
    <>
      <Head title="¿Cuánto sale el viaje?" text="Es una estimación: el precio final se calcula al terminar el viaje." />
      <div className="est2">
        <form className="card ef" onSubmit={submit} noValidate>
          <div>
            <span className="lbl s">Vehículo</span>
            <div className="vt" role="group" aria-label="Vehículo">
              {(['auto', 'moto'] as const).map((v) => (
                <button key={v} type="button" aria-pressed={veh === v} onClick={() => setVeh(v)}>
                  <Ic n={v === 'auto' ? 'car' : 'moto'} s={20} /><b>{v === 'auto' ? 'Auto' : 'Moto'}</b>
                  {rules[v] && <small>{ars(rules[v].precio_por_km)}/km</small>}
                </button>
              ))}
            </div>
          </div>
          <div className="row">
            <div>
              <label className="lbl s" htmlFor="km">Distancia</label>
              <div className="unit"><input className="in" id="km" inputMode="decimal" autoComplete="off" value={km} onChange={(e) => { setPreset(null); setKm(clean(e.target.value)) }} /><span>km</span></div>
            </div>
            <div>
              <label className="lbl s" htmlFor="mi">Duración</label>
              <div className="unit"><input className="in" id="mi" inputMode="numeric" autoComplete="off" value={min} onChange={(e) => { setPreset(null); setMin(clean(e.target.value)) }} /><span>min</span></div>
            </div>
          </div>
          <div>
            <span className="lbl s">Frecuentes</span>
            <div className="chips" role="group" aria-label="Destinos frecuentes">
              {FREC.map(([n, k, m]) => (
                <button key={n} type="button" className="chip-btn" aria-pressed={preset === n} onClick={() => pickPreset(n, k, m)}>{n}</button>
              ))}
            </div>
          </div>
          {!ok && <p className="hint">Cargá una distancia entre 0.1 y 200 km y una duración entre 1 y 300 minutos.</p>}
          <button className="btn pri" type="submit" style={{ width: '100%', minHeight: 50 }} disabled={!ok || ops.busy('est')}>Calcular precio</button>
        </form>
        <section className="card er" aria-live="polite">{right}</section>
      </div>
    </>
  )
}

/* ---------- Medios de pago ---------- */

function Medios({ ops, toast }: Ctx) {
  const [medios, setMedios] = useState<PaymentMethod[] | null>(null)
  const [adding, setAdding] = useState(false)
  const [baja, setBaja] = useState<PaymentMethod | null>(null)

  const load = useCallback(() => {
    ops.run('medios', {
      op: 'consulta', method: 'GET', path: '/api/v1/medios-pago', wait: 'Buscando tus medios de pago…', cancellable: true,
      execute: (signal, key) => getPaymentMethods(CLIENTE_ID, signal, key),
      onOk: setMedios,
    })
  }, [ops.run])
  useEffect(load, [load])

  function makeDefault(m: PaymentMethod, prev?: PaymentMethod) {
    ops.run('pred', {
      op: 'medio', method: 'PATCH', path: `/api/v1/medios-pago/${m.id}`, wait: 'Actualizando el medio por defecto…',
      execute: (_s, key) => updatePaymentMethod(m.id, { predeterminado: true }, key),
      onOk: (upd) => {
        setMedios((cur) => cur?.map((x) => ({ ...x, predeterminado: x.id === upd.id })) ?? null)
        const label = m.alias || TIPO[m.tipo][0]
        toast(`"${label}" es ahora tu medio por defecto.`, prev ? () => makeDefault(prev) : undefined)
      },
    })
  }

  function remove(m: PaymentMethod) {
    ops.run('baja', {
      op: 'baja', method: 'DELETE', path: `/api/v1/medios-pago/${m.id}`, wait: 'Dando de baja…',
      execute: (_s, key) => removePaymentMethod(m.id, key),
      onOk: () => { load(); toast(`"${m.alias || TIPO[m.tipo][0]}" se dio de baja.`) },
    })
  }

  return (
    <>
      <Head
        title="Medios de pago"
        text="El predeterminado se usa cuando un viaje termina sin que elijas otro."
        action={<button className="btn pri" type="button" onClick={() => setAdding(true)}><Ic n="plus" s={18} />Agregar medio</button>}
      />
      <OpBox id="medios" ops={ops} />
      <OpBox id="baja" ops={ops} />
      <OpBox id="pred" ops={ops} />
      {medios && (
        <div className="list">
          {medios.length ? medios.map((m) => {
            const label = m.alias || TIPO[m.tipo][0]
            return (
              <div className="card item" key={m.id}>
                <span className="ico"><Ic n={TIPO[m.tipo][1]} /></span>
                <div className="txt"><b>{label}</b><small>{m.tipo === 'tarjeta' && m.ultimos_4 ? `Tarjeta terminada en ${m.ultimos_4}` : TIPO[m.tipo][0]}</small></div>
                {m.predeterminado
                  ? <span className="defb on"><Ic n="check" s={16} />Predeterminado</span>
                  : <button className="defb" type="button" disabled={ops.busy('pred')} onClick={() => makeDefault(m, medios.find((x) => x.predeterminado))}>Usar por defecto</button>}
                <button className="btn dan sm" type="button" aria-label={`Dar de baja ${label}`} onClick={() => setBaja(m)}>Dar de baja</button>
              </div>
            )
          }) : <div className="card empty">Todavía no tenés medios de pago. Sin uno, los viajes se cobran en efectivo.</div>}
        </div>
      )}
      <p className="note">Los datos completos de la tarjeta los guarda la pasarela. Esta app solo conoce los últimos 4 dígitos.</p>
      {adding && <NuevoMedio ops={ops} existentes={medios ?? []} onClose={() => setAdding(false)} onSaved={(m) => { setAdding(false); load(); toast(`"${m.alias || TIPO[m.tipo][0]}" quedó guardado.`) }} />}
      {baja && (
        <Confirm
          title="¿Dar de baja este medio?"
          text={`"${baja.alias || TIPO[baja.tipo][0]}" no se podrá usar en nuevos viajes. Los pagos anteriores no cambian.`}
          ok="Dar de baja"
          onOk={() => remove(baja)}
          onClose={(cancelled) => { setBaja(null); if (cancelled) toast('Cancelado. No se hizo ningún cambio.') }}
        />
      )}
    </>
  )
}

function NuevoMedio({ ops, existentes, onClose, onSaved }: { ops: Operaciones; existentes: PaymentMethod[]; onClose: () => void; onSaved: (m: PaymentMethod) => void }) {
  const tieneEfectivo = existentes.some((m) => m.tipo === 'efectivo')
  const [tipo, setTipo] = useState<PaymentMethodType>('tarjeta')
  const [alias, setAlias] = useState('')
  const [u4, setU4] = useState('')
  const [pred, setPred] = useState(false)
  // Con VITE_MP_PUBLIC_KEY la billetera virtual es Mercado Pago: se vincula con el Brick (Sandbox).
  // La tarjeta se carga con nombre y últimos 4. Sin public key (modo simulado, CI) la billetera
  // también usa el alta simple con token de demo: no hay pasarela real.
  const mpKey = mpPublicKey()
  const usarBrick = tipo === 'billetera_virtual' && mpKey !== ''
  const [aviso, setAviso] = useState('')
  // Misma tarjeta = mismos últimos 4 y mismo alias. Solo los 4 dígitos no alcanzan:
  // un cliente puede tener una Visa y una Mastercard que terminen igual.
  const normalizar = (v?: string | null) => (v ?? '').trim().toLocaleLowerCase('es')
  const esRepetida = (ultimos: string, nombre: string) => existentes.some(
    (m) => m.tipo === 'tarjeta' && m.ultimos_4 === ultimos && normalizar(m.alias) === normalizar(nombre))
  const tarjetaRepetida = tipo === 'tarjeta' && /^\d{4}$/.test(u4) && alias.trim() !== '' && esRepetida(u4, alias)
  const valid = (tipo === 'efectivo' ? !tieneEfectivo : alias.trim()) && (tipo !== 'tarjeta' || /^\d{4}$/.test(u4)) && !tarjetaRepetida

  useEffect(() => () => ops.close('medio'), [ops.close])
  useEffect(() => setAviso(''), [alias, tipo])

  function guardar(token_pasarela?: string, ultimos_4: string | undefined = u4, nombre = alias.trim()) {
    const body = {
      cliente_id: CLIENTE_ID,
      tipo,
      alias: tipo === 'efectivo' ? 'Efectivo' : nombre,
      predeterminado: pred,
      // Sin Mercado Pago la demo genera un token de prueba; con el Brick llega `mp|token|medio`.
      ...(tipo !== 'efectivo' ? { token_pasarela: token_pasarela ?? `tok_demo_${crypto.randomUUID()}` } : {}),
      ...(tipo === 'tarjeta' && ultimos_4 ? { ultimos_4 } : {}),
    }
    ops.run('medio', {
      op: 'medio', method: 'POST', path: '/api/v1/medios-pago', wait: 'Guardando en la pasarela…',
      execute: (_s, key) => registerPaymentMethod(body, key),
      onOk: onSaved,
    })
  }

  function submit(e: FormEvent) {
    e.preventDefault()
    if (!valid || usarBrick) return
    guardar()
  }

  // Billetera Mercado Pago: el nombre es opcional ("Mercado Pago (Visa 3704)").
  // El contrato no admite ultimos_4 en billeteras, así que van solo en el nombre.
  function onBilleteraMp(tarjeta: TarjetaTokenizada) {
    if (ops.busy('medio')) return
    const nombre = alias.trim() || `Mercado Pago (${aliasTarjetaMp(tarjeta.payment_method_id, tarjeta.ultimos_4)})`
    if (existentes.some((m) => m.tipo === 'billetera_virtual' && normalizar(m.alias) === normalizar(nombre))) {
      setAviso(`Ya tenés la billetera "${nombre}". Usá otro nombre y volvé a vincularla.`)
      return
    }
    guardar(tarjeta.token_pasarela, undefined, nombre)
  }

  const campos = (
    <>
        <div>
          <span className="lbl">Tipo</span>
          <div className="chips" role="group" aria-label="Tipo">
            {(Object.keys(TIPO) as PaymentMethodType[]).map((k) => (
              <button key={k} type="button" className="chip-btn" aria-pressed={tipo === k} disabled={k === 'efectivo' && tieneEfectivo} title={k === 'efectivo' && tieneEfectivo ? 'Ya tenés efectivo registrado' : undefined} onClick={() => setTipo(k)}>{TIPO[k][0]}</button>
            ))}
          </div>
          {tieneEfectivo && <p className="note" style={{ marginTop: 8 }}>Ya tenés efectivo registrado.</p>}
        </div>
        {tipo !== 'efectivo' && (
          <div>
            <label className="lbl" htmlFor="alias">Nombre para reconocerlo{usarBrick && <span className="note"> (opcional)</span>}</label>
            <input className="in" id="alias" maxLength={50} placeholder={usarBrick ? 'Ej: Mi Mercado Pago' : tipo === 'tarjeta' ? 'Ej: Visa del trabajo' : 'Ej: Mi billetera'} autoComplete="off" autoFocus value={alias} onChange={(e) => setAlias(e.target.value)} />
          </div>
        )}
        {tipo === 'tarjeta' && !usarBrick && (
          <div>
            <label className="lbl" htmlFor="u4">Últimos 4 dígitos</label>
            <input className="in" id="u4" inputMode="numeric" maxLength={4} placeholder="0000" style={{ maxWidth: 150 }} autoComplete="off" value={u4} onChange={(e) => setU4(e.target.value.replace(/\D/g, ''))} />
            {tarjetaRepetida && <p className="hint" style={{ marginTop: 8 }}>Ya tenés la tarjeta "{alias.trim()}" terminada en {u4}.</p>}
          </div>
        )}
        {usarBrick && <p className="note" style={{ margin: 0 }}>Billetera Mercado Pago en modo prueba (Sandbox): vinculala con una tarjeta de prueba, no una real. Guardarla no cobra nada.</p>}
        <label style={{ display: 'flex', alignItems: 'center', gap: 12, minHeight: 44 }}>
          <input type="checkbox" checked={pred} onChange={(e) => setPred(e.target.checked)} style={{ width: 20, height: 20, accentColor: 'var(--acc)' }} />
          Usarlo por defecto
        </label>
        {aviso && <p className="hint" role="alert" style={{ margin: 0 }}>{aviso}</p>}
        <OpBox id="medio" ops={ops} />
        <div className="acts" style={{ justifyContent: 'flex-end', marginTop: usarBrick ? 'auto' : undefined }}>
          <button type="button" className="btn sec" onClick={onClose}>Cerrar</button>
          {!usarBrick && <button type="submit" className="btn pri" disabled={!valid || ops.busy('medio')}>Guardar</button>}
        </div>
    </>
  )

  return (
    <Modal onClose={onClose} className={usarBrick ? 'wide' : undefined}>
      <form onSubmit={submit} noValidate className={usarBrick ? 'mp-grid' : undefined}>
        <h2>Agregar medio de pago</h2>
        {usarBrick ? (
          <>
            <div className="mp-col">{campos}</div>
            <div className="mp-brick">
              <MercadoPagoCardBrick publicKey={mpKey} payerEmail={mpPayerEmail()} submitText="Guardar billetera" onToken={onBilleteraMp} disabled={ops.busy('medio')} />
            </div>
          </>
        ) : campos}
      </form>
    </Modal>
  )
}

/* ---------- Mis pagos ---------- */

function Pagos({ ops }: Ctx) {
  const [pagos, setPagos] = useState<Payment[] | null>(null)
  const [pf, setPf] = useState('todos')

  useEffect(() => {
    ops.run('pagos', {
      op: 'consulta', method: 'GET', path: '/api/v1/pagos', wait: 'Buscando tus pagos…', cancellable: true,
      execute: (signal, key) => getPayments(CLIENTE_ID, signal, key),
      onOk: setPagos,
    })
  }, [ops.run])

  const F = [['todos', 'Todos'], ['aprobado', 'Aprobados'], ['pendiente', 'Pendientes'], ['rechazado', 'Rechazados'], ['reemb', 'Reembolsos']]
  const all = pagos ?? []
  const rows = all.filter((p) => pf === 'todos' || (pf === 'reemb' ? p.estado.startsWith('reembolsado') : p.estado === pf))
  const tot = all.filter((p) => p.estado === 'aprobado').reduce((a, p) => a + p.monto, 0)
  const showE = pf === 'todos' || pf === 'reemb'

  return (
    <>
      <Head title="Mis pagos" text={<>Total aprobado: <b>{ars(tot)}</b>.</>} />
      <div className="chips" role="group" aria-label="Filtrar por estado">
        {F.map(([k, n]) => <button key={k} type="button" className="chip-btn" aria-pressed={pf === k} onClick={() => setPf(k)}>{n}</button>)}
      </div>
      <OpBox id="pagos" ops={ops} />
      {pagos && (
        <div className="card" style={{ padding: '6px 8px' }}>
          {rows.length ? (
            <div className="scroll">
              <table className="stack">
                <thead><tr><th>Fecha</th><th>Concepto</th><th>Medio</th><th className="num">Monto</th>{showE && <th>Estado</th>}</tr></thead>
                <tbody>
                  {rows.map((p) => (
                    <tr key={p.id}>
                      <td data-l="Fecha">{shortDate(p.creado_en)}</td>
                      <td data-l="Concepto">{p.concepto === 'viaje' ? 'Viaje' : 'Cargo por cancelación'}</td>
                      <td data-l="Medio">{p.metodo ? TIPO[p.metodo][0] : 'No especificado'}</td>
                      <td data-l="Monto" className="num"><b>{ars(p.monto)}</b></td>
                      {showE && <td data-l="Estado"><span className={`pill ${EST[p.estado]}`}>{ESTX[p.estado]}</span></td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <div className="empty">{all.length ? 'No hay pagos con este estado.' : 'Todavía no tenés pagos registrados.'}</div>}
        </div>
      )}
    </>
  )
}

/* ---------- Saldo ---------- */

function CondSel({ role, condId, setCondId }: Ctx) {
  if (role !== 'operador' && role !== 'conductor') return null
  return (
    <div style={{ maxWidth: 340 }}>
      <label className="lbl" htmlFor="cond">Conductor</label>
      <select className="in" id="cond" value={condId} onChange={(e) => setCondId(e.target.value)}>
        {CONDS.map((c, idx) => (
          <option key={c.id} value={c.id}>
            {c.name}{role === 'conductor' && idx > 0 ? ' (otro conductor)' : ''}
          </option>
        ))}
      </select>
    </div>
  )
}

function Saldo(ctx: Ctx) {
  const { ops, role, condId } = ctx
  const [bal, setBal] = useState<Balance | null>(null)

  useEffect(() => {
    setBal(null)
    ops.run('saldo', {
      op: 'consulta', method: 'GET', path: `/api/v1/liquidaciones/saldos/${condId}`, wait: 'Calculando el saldo…', cancellable: true,
      execute: (signal, key) => getBalance(condId, signal, key),
      onOk: setBal,
    })
  }, [ops.run, condId])

  const por = bal?.saldo_pendiente_liquidar ?? 0
  const ap = bal?.liquidado_pendiente_transferir ?? 0
  const tr = bal?.total_transferido ?? 0
  const all = por + ap + tr || 1
  const pc = (v: number) => `${(v / all * 100).toFixed(1)}%`

  return (
    <>
      <Head title={role === 'operador' ? 'Saldo del conductor' : 'Tu saldo'} text="Lo que generaste con tus viajes, separado según en qué etapa está." />
      <CondSel {...ctx} />
      <OpBox id="saldo" ops={ops} />
      {bal && (
        <>
          <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
            <div>
              <div style={{ color: 'var(--mute)', fontWeight: 500 }}>A cobrar en total</div>
              <div className="fig-n" style={{ marginTop: 8 }}>{ars(por + ap)}</div>
            </div>
            <div className="bar" aria-hidden="true">
              <i style={{ width: pc(tr), background: '#BCD3C4' }} /><i style={{ width: pc(ap), background: '#7FAE92' }} /><i style={{ width: pc(por), background: 'var(--acc)' }} />
            </div>
            <div className="legend">
              <span><i style={{ background: '#BCD3C4' }} />Transferido</span>
              <span><i style={{ background: '#7FAE92' }} />Liquidado, falta transferir</span>
              <span><i style={{ background: 'var(--acc)' }} />Por liquidar</span>
            </div>
          </section>
          <div className="figs">
            <div className="card"><small>Por liquidar</small><strong className="num" style={{ textAlign: 'left' }}>{ars(por)}</strong></div>
            <div className="card"><small>Liquidado, a transferir</small><strong className="num" style={{ textAlign: 'left' }}>{ars(ap)}</strong></div>
            <div className="card"><small>Total transferido</small><strong className="num" style={{ textAlign: 'left' }}>{ars(tr)}</strong></div>
          </div>
        </>
      )}
    </>
  )
}

/* ---------- Liquidaciones ---------- */

function Liqs(ctx: Ctx) {
  const { ops, role, condId, toast } = ctx
  const op = role === 'operador'
  const [liqs, setLiqs] = useState<Settlement[] | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [nueva, setNueva] = useState(false)
  const [transf, setTransf] = useState<Settlement | null>(null)
  const [anular, setAnular] = useState<Settlement | null>(null)

  const load = useCallback(() => {
    ops.run('liqs', {
      op: 'consulta', method: 'GET', path: '/api/v1/liquidaciones', wait: 'Buscando liquidaciones…', cancellable: true,
      execute: (signal, key) => getSettlements(condId, signal, key),
      onOk: setLiqs,
    })
  }, [ops.run, condId])
  useEffect(() => { setLiqs(null); setOpen(null); load() }, [load])

  const replace = (l: Settlement) => setLiqs((cur) => cur?.map((x) => (x.id === l.id ? l : x)) ?? null)

  return (
    <>
      <Head
        title="Liquidaciones"
        text="Cada semana se suman los viajes cobrados y se descuenta la comisión y lo cobrado en efectivo."
        action={op ? <button className="btn pri" type="button" onClick={() => setNueva(true)}><Ic n="plus" s={18} />Nueva liquidación</button> : undefined}
      />
      <CondSel {...ctx} />
      <OpBox id="liqs" ops={ops} />
      <OpBox id="liq" ops={ops} />
      <OpBox id="transf" ops={ops} />
      {liqs && (
        <div className="list">
          {liqs.length ? liqs.map((l) => {
            const o = open === l.id
            return (
              <div className="card" style={{ padding: 0 }} key={l.id}>
                <button className="item" type="button" aria-expanded={o} onClick={() => setOpen(o ? null : l.id)} style={{ width: '100%', border: 0, background: 'transparent', padding: '18px 22px', cursor: 'pointer', textAlign: 'left', minHeight: 72 }}>
                  <div className="txt"><b>{shortDate(l.periodo_desde)} al {shortDate(l.periodo_hasta)}</b><small>{l.pago_ids.length} pagos · L-{shortId(l.id)}</small></div>
                  <span className="num" style={{ font: "800 20px 'Plus Jakarta Sans',sans-serif" }}>{ars(l.monto_neto)}</span>
                  <span className={`pill ${EST[l.estado]}`}>{ESTX[l.estado]}</span>
                </button>
                {o && (
                  <div className="det" style={{ padding: '0 22px 20px', display: 'flex', flexDirection: 'column', gap: 14 }}>
                    <div className="lines">
                      <div><span>Bruto de {l.pago_ids.length} pagos</span><span className="num">{ars(l.monto_bruto)}</span></div>
                      <div><span>Comisión de la plataforma</span><span className="num">− {ars(l.comision_plataforma)}</span></div>
                      <div><span>Cobrado en efectivo</span><span className="num">− {ars(l.cobrado_en_efectivo)}</span></div>
                      <div><b>Neto</b><b className="num">{ars(l.monto_neto)}</b></div>
                    </div>
                    {l.referencia_transferencia && <p className="note" style={{ fontSize: 14.5 }}>Referencia de transferencia: <b>{l.referencia_transferencia}</b></p>}
                    {op && l.estado === 'pendiente' && (
                      <div className="acts">
                        <button className="btn pri" type="button" disabled={ops.busy('transf')} onClick={() => setTransf(l)}>Marcar transferida</button>
                        <button className="btn dan" type="button" onClick={() => setAnular(l)}>Anular</button>
                      </div>
                    )}
                  </div>
                )}
              </div>
            )
          }) : <div className="card empty">No hay liquidaciones para este conductor.</div>}
        </div>
      )}

      {nueva && (
        <NuevaLiq
          ctx={ctx}
          onClose={(cancelled) => { setNueva(false); if (cancelled) toast('Cancelado. No se generó nada.') }}
          onDone={(l) => { setLiqs((cur) => [l, ...(cur ?? [])]); setOpen(l.id); toast('Liquidación generada.') }}
        />
      )}
      {transf && (
        <Transferir
          liq={transf}
          onClose={(cancelled) => { setTransf(null); if (cancelled) toast('Cancelado. No se hizo ningún cambio.') }}
          onOk={(ref) => ops.run('transf', {
            op: 'transf', method: 'POST', path: `/api/v1/liquidaciones/${transf.id}/transferencia`, wait: 'Registrando la transferencia…',
            execute: (_s, key) => confirmTransfer(transf.id, ref, key),
            onOk: (l) => { replace(l); toast(`Liquidación L-${shortId(l.id)} marcada como transferida.`) },
          })}
        />
      )}
      {anular && (
        <Confirm
          title="¿Anular esta liquidación?"
          text={`Los ${anular.pago_ids.length} pagos vuelven a quedar por liquidar. Esto no se puede deshacer desde acá.`}
          ok="Anular"
          onOk={() => {
            const target = anular
            ops.run('liq', {
              op: 'liq', method: 'POST', path: `/api/v1/liquidaciones/${target.id}/anulacion`, wait: 'Anulando…',
              execute: (_s, key) => voidSettlement(target.id, key),
              onOk: (l) => { replace(l); toast(`Liquidación L-${shortId(l.id)} anulada.`) },
            })
          }}
          onClose={(cancelled) => { setAnular(null); if (cancelled) toast('Cancelado. No se hizo ningún cambio.') }}
        />
      )}
    </>
  )
}

function NuevaLiq({ ctx, onClose, onDone }: { ctx: Ctx; onClose: (cancelled: boolean) => void; onDone: (l: Settlement) => void }) {
  const { ops, condId } = ctx
  const today = new Date()
  const [desde, setDesde] = useState(isoDay(new Date(today.getTime() - 6 * 864e5)))
  const [hasta, setHasta] = useState(isoDay(today))
  const [pend, setPend] = useState<number | null>(null)

  useEffect(() => {
    const c = new AbortController()
    getBalance(condId, c.signal).then((b) => setPend(b.saldo_pendiente_liquidar)).catch(() => undefined)
    return () => c.abort()
  }, [condId])

  function submit(e: FormEvent) {
    e.preventDefault()
    const body = { beneficiario_id: condId, periodo_desde: desde, periodo_hasta: hasta }
    ops.run('liq', {
      op: 'liq', method: 'POST', path: '/api/v1/liquidaciones', wait: 'Generando la liquidación…',
      execute: (_s, key) => createSettlement(body, key),
      onOk: onDone,
    })
    onClose(false)
  }

  return (
    <Modal onClose={() => onClose(true)}>
      <form onSubmit={submit}>
        <h2>Nueva liquidación</h2>
        <p style={{ margin: 0, color: 'var(--mute)' }}>{CONDS.find((c) => c.id === condId)?.name}</p>
        <div className="row">
          <div><label className="lbl" htmlFor="ld">Desde</label><input className="in" type="date" id="ld" value={desde} onChange={(e) => setDesde(e.target.value)} required /></div>
          <div><label className="lbl" htmlFor="lh">Hasta</label><input className="in" type="date" id="lh" value={hasta} onChange={(e) => setHasta(e.target.value)} required /></div>
        </div>
        <p className="note" style={{ fontSize: 14.5 }}>
          {pend === null ? 'Se incluyen los pagos aprobados del período que todavía no están liquidados.' : `Se incluyen los pagos aprobados por ${ars(pend)} que todavía no están liquidados.`}
        </p>
        <div className="acts" style={{ justifyContent: 'flex-end' }}>
          <button className="btn sec" type="button" onClick={() => onClose(true)}>Cancelar</button>
          <button className="btn pri" type="submit" disabled={!desde || !hasta || desde > hasta}>Generar</button>
        </div>
      </form>
    </Modal>
  )
}

function Transferir({ liq, onClose, onOk }: { liq: Settlement; onClose: (cancelled: boolean) => void; onOk: (ref: string) => void }) {
  const [ref, setRef] = useState(`TRF-${Math.floor(10000 + Math.random() * 90000)}`)
  return (
    <Modal onClose={() => onClose(true)}>
      <form onSubmit={(e) => { e.preventDefault(); if (ref.trim()) { onOk(ref.trim()); onClose(false) } }}>
        <h2>Marcar como transferida</h2>
        <p style={{ margin: 0, color: 'var(--mute)' }}>Liquidación L-{shortId(liq.id)} · {ars(liq.monto_neto)}</p>
        <div>
          <label className="lbl" htmlFor="ref">Referencia de la transferencia</label>
          <input className="in" id="ref" maxLength={100} autoComplete="off" autoFocus value={ref} onChange={(e) => setRef(e.target.value)} />
        </div>
        <div className="acts" style={{ justifyContent: 'flex-end' }}>
          <button className="btn sec" type="button" onClick={() => onClose(true)}>Cancelar</button>
          <button className="btn pri" type="submit" disabled={!ref.trim()}>Confirmar</button>
        </div>
      </form>
    </Modal>
  )
}

/* ---------- Menús de la barra lateral ---------- */

function Picker<K extends string>({ caption, label, options, value, onPick, open, setOpen }: {
  caption: string
  label: string
  options: { key: K; title: string; desc: string; icon: ReactNode; bg?: string; fg?: string }[]
  value: K
  onPick: (k: K) => void
  open: boolean
  setOpen: (o: boolean) => void
}) {
  const cur = options.find((o) => o.key === value)!
  return (
    <div className="grp">
      <span className="cap">{caption}</span>
      <div className="acct" onClick={(e) => e.stopPropagation()}>
        <div className="acct-menu" role="menu" aria-label={label} hidden={!open}>
          {options.map((o) => (
            <button key={o.key} type="button" className="acct-opt" role="menuitemradio" aria-checked={o.key === value} onClick={() => { onPick(o.key); setOpen(false) }}>
              <span className="av" style={{ background: o.bg, color: o.fg }}>{o.icon}</span>
              <span className="who-t"><b>{o.title}</b><small>{o.desc}</small></span>
              {o.key === value && <Ic n="check" s={18} />}
            </button>
          ))}
        </div>
        <button type="button" className="who" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}>
          <span className="av" style={{ background: cur.bg, color: cur.fg }}>{cur.icon}</span>
          <span className="who-t"><b>{cur.title}</b><small>{cur.desc}</small></span>
          <Ic n="chevron" s={18} />
        </button>
      </div>
    </div>
  )
}

/* ---------- App ---------- */

const VIEWS: Record<View, (ctx: Ctx) => ReactNode> = {
  estimar: (c) => <Estimar {...c} />,
  medios: (c) => <Medios {...c} />,
  pagos: (c) => <Pagos {...c} />,
  saldo: (c) => <Saldo {...c} />,
  liqs: (c) => <Liqs {...c} />,
}

function viewFromHash(role: Role): View {
  const h = window.location.hash.slice(1) as View
  return NAV[role].some((n) => n[0] === h) ? h : NAV[role][0][0]
}

export default function App() {
  const [account, setAccount] = useState<AccountId>(() => {
    setAuthSession('cliente')
    return 'cliente'
  })
  const role = roleFromAccount(account)
  const [view, setView] = useState<View>(() => viewFromHash('cliente'))
  const [mode, setMode] = useState<ServerMode>('normal')
  const [condId, setCondId] = useState(CONDS[0].id)
  const [menu, setMenu] = useState<'mode' | 'acct' | null>(null)
  const [sideOpen, setSideOpen] = useState(false)
  const [toastState, setToastState] = useState<{ msg: string; undo?: () => void; n: number } | null>(null)
  const ops = useOperaciones()

  useEffect(() => {
    const onHash = () => { setView(viewFromHash(role)); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [role])

  useEffect(() => {
    if (!toastState) return
    const t = setTimeout(() => setToastState(null), 6000)
    return () => clearTimeout(t)
  }, [toastState])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') { setSideOpen(false); setMenu(null) } }
    const onClick = () => setMenu(null)
    document.addEventListener('keydown', onKey)
    document.addEventListener('click', onClick)
    return () => { document.removeEventListener('keydown', onKey); document.removeEventListener('click', onClick) }
  }, [])

  const toast: ToastFn = useCallback((msg, undo) => setToastState((t) => ({ msg, undo, n: (t?.n ?? 0) + 1 })), [])

  function pickMode(m: ServerMode) {
    if (m === mode) return
    setServerMode(m)
    setMode(m)
    toast(`Respuesta del servidor: ${MODES.find((x) => x[0] === m)![1]}.`)
  }

  function pickAccount(next: AccountId) {
    setSideOpen(false)
    if (next === account) return
    const nextRole = roleFromAccount(next)
    setAuthSession(authFromAccount(next))
    const first = nextRole === role ? view : NAV[nextRole][0][0]
    setAccount(next)
    setView(first)
    setCondId(CONDS[0].id)
    window.location.hash = first
    const label = ACCOUNTS.find((x) => x[0] === next)![1]
    toast(next === 'sin_sesion' ? 'Sesión cerrada: las consultas irán sin token JWT.' : `Entraste como ${label}.`)
  }

  const ctx: Ctx = { ops, toast, role, condId, setCondId }

  return (
    <>
      <div className="top">
        <button className="btn" type="button" aria-label="Abrir menú" aria-expanded={sideOpen} onClick={() => setSideOpen(!sideOpen)}><Ic n="menu" s={20} /></button>
        <b>{TITLES[view]}</b>
      </div>
      <div className="shell">
        <aside className={sideOpen ? 'open' : undefined} aria-label="Menú principal">
          <div className="brand">
            <div className="logo"><Ic n="card" s={22} /></div>
            <div><b>Tarifas y pagos</b><span>Movilidad urbana</span></div>
          </div>
          <nav aria-label="Secciones">
            {NAV[role].map(([k, n, i]) => (
              <a key={k} className="nav" href={`#${k}`} aria-current={view === k ? 'page' : undefined} onClick={() => setSideOpen(false)}>
                <Ic n={i} s={20} />{n}
              </a>
            ))}
          </nav>
          <div style={{ marginTop: 'auto', display: 'flex', flexDirection: 'column', gap: 22 }}>
            <Picker
              caption="Respuesta del servidor"
              label="Respuesta del servidor"
              options={MODES.map(([key, title, desc, icon, bg, fg]) => ({ key, title, desc, icon: <Ic n={icon} s={18} />, bg, fg }))}
              value={mode}
              onPick={pickMode}
              open={menu === 'mode'}
              setOpen={(o) => setMenu(o ? 'mode' : null)}
            />
            <Picker
              caption="Cuenta"
              label="Cambiar de cuenta"
              options={ACCOUNTS.map(([key, title, desc]) => ({ key, title, desc, icon: key === 'sin_sesion' ? '!' : desc[0] }))}
              value={account}
              onPick={pickAccount}
              open={menu === 'acct'}
              setOpen={(o) => setMenu(o ? 'acct' : null)}
            />
          </div>
        </aside>
        <main>
          <div className={`col enter${view === 'estimar' ? ' wide' : ''}`} key={`${account}-${view}`} aria-live="polite">
            {VIEWS[view](ctx)}
          </div>
        </main>
      </div>
      {toastState && (
        <div className="toast" role="status" key={toastState.n}>
          <Ic n="check" s={18} />
          <span>{toastState.msg}</span>
          {toastState.undo && (
            <button className="btn" type="button" onClick={() => { toastState.undo?.(); setToastState(null) }}>Deshacer</button>
          )}
        </div>
      )}
    </>
  )
}
