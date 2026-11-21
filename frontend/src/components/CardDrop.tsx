import { useState } from 'react'
import { api, errorMessage } from '../lib/api'
import { sar } from '../lib/money'

const SAR_PER_USD = 3.75
import type { PurchaseRequest } from '../types'

/** Real money: purchases Flaire approved that wait for a one-time card the owner makes in their own bank. */
export function CardDrop({ items, onDone }: { items: PurchaseRequest[]; onDone: () => void }) {
  const rows = items.filter((r) => r.status === 'awaiting_card')
  if (rows.length === 0) return null
  return (
    <section className="rounded-[20px] border border-[#F2C9A0] bg-[#FFF3E6] px-[22px] py-5" aria-label="Add a one-time card">
      <h2 className="font-display text-[18px] font-semibold text-[#5A2A00]">Add a one-time card (real money)</h2>
      <p className="text-[14px] text-neutral-700 mt-1">
        Flaire approved these. In your bank app, make a one-time virtual card and set its limit to exactly the amount below. Paste it once. It is
        encrypted, shown to the AI employee a single time, then wiped. Nothing is charged until the AI employee uses it at the shop.
      </p>
      <ul className="mt-3 divide-y divide-[#F2C9A0]">
        {rows.map((r) => (
          <Row key={r.id} r={r} onDone={onDone} />
        ))}
      </ul>
    </section>
  )
}

function Row({ r, onDone }: { r: PurchaseRequest; onDone: () => void }) {
  const [f, setF] = useState({ number: '', exp_month: '', exp_year: '', cvv: '' })
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const usd = (r.amount / 100 / SAR_PER_USD).toFixed(2)
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.value })
  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setErr(null)
    try {
      await api.post(`/purchase-requests/${r.id}/card-drop`, f)
      setF({ number: '', exp_month: '', exp_year: '', cvv: '' })
      onDone()
    } catch (x) {
      setErr(errorMessage(x))
    } finally {
      setBusy(false)
    }
  }
  return (
    <li className="py-4">
      <div className="font-semibold">{r.merchant} <span className="text-neutral-500 font-normal">by {r.agent_name}</span></div>
      <div className="text-[13px] text-neutral-600">Set the card limit to {sar(r.amount)} (about USD {usd}).</div>
      <form onSubmit={submit} autoComplete="off" className="mt-3 grid grid-cols-2 sm:grid-cols-4 gap-2">
        <input className="input col-span-2" inputMode="numeric" placeholder="Card number" autoComplete="off" value={f.number} onChange={set('number')} required />
        <input className="input" inputMode="numeric" placeholder="MM" maxLength={2} autoComplete="off" value={f.exp_month} onChange={set('exp_month')} required />
        <input className="input" inputMode="numeric" placeholder="YYYY" maxLength={4} autoComplete="off" value={f.exp_year} onChange={set('exp_year')} required />
        <input className="input" inputMode="numeric" placeholder="CVV" maxLength={4} autoComplete="off" value={f.cvv} onChange={set('cvv')} required />
        <button className="btn-primary text-sm sm:col-span-3" disabled={busy}>{busy ? 'Saving' : 'Give this card to the AI employee, once'}</button>
      </form>
      {err && <p className="text-[13px] text-red-700 mt-2">{err}</p>}
    </li>
  )
}
