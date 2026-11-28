import { useState } from 'react'
import { api, errorMessage } from '../lib/api'
import { useFetch } from '../lib/useFetch'
import { sar } from '../lib/money'
import { ErrorNote } from '../components/ErrorNote'

type Executor = { id: number; name: string; status: string; online: boolean; last_seen_at: string | null; card: { nickname: string | null; network: string | null; last4: string | null } }
type Job = {
  id: number; request_id: number; state: string; merchant: string; amount: number; currency: string; reserved: boolean
  merchant_amount_minor: number | null; merchant_currency: string | null; merchant_ref: string | null
  events: { state: string; at: string; note?: string }[]; updated_at: string
}
type Created = Executor & { api_key: string; signing_secret: string }

const TONE: Record<string, string> = {
  PAYMENT_CONFIRMED: 'bg-emerald-100 text-emerald-900', FULFILLMENT_CONFIRMED: 'bg-emerald-100 text-emerald-900', PAYMENT_DECLINED: 'bg-red-100 text-red-900',
  FAILED: 'bg-red-100 text-red-900', CANCELLED: 'bg-neutral-200 text-neutral-800', UNKNOWN: 'bg-amber-100 text-amber-900', AUTHENTICATION_REQUIRED: 'bg-amber-100 text-amber-900',
}

/** Real money. Everything here is live, never sandbox: the executor on your own computer holds the card, Flaire only authorizes and records. */
export default function LivePaymentsPage() {
  const execs = useFetch(() => api.get<Executor[]>('/executors').then((r) => r.data), [])
  const jobs = useFetch(() => api.get<Job[]>('/live-transactions').then((r) => r.data), [])
  const [created, setCreated] = useState<Created | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [form, setForm] = useState({ name: 'My computer', card_nickname: '', card_network: '', card_last4: '' })

  async function register(e: React.FormEvent) {
    e.preventDefault()
    setErr(null)
    try {
      const { data } = await api.post<Created>('/executors', { ...form, card_nickname: form.card_nickname || null, card_network: form.card_network || null, card_last4: form.card_last4 || null })
      setCreated(data)
      void execs.refetch()
    } catch (x) {
      setErr(errorMessage(x))
    }
  }
  async function resolve(j: Job, state: string) {
    const note = window.prompt('What does your bank statement show? (a short note)') || ''
    if (note.length < 3) return
    try {
      await api.post(`/live-transactions/${j.id}/resolve`, { state, note })
      void jobs.refetch()
    } catch (x) {
      setErr(errorMessage(x))
    }
  }

  return (
    <div className="flex flex-col gap-5 max-w-[980px]">
      <div className="rounded-[18px] bg-[#FFF3E6] border border-[#F2C9A0] px-5 py-4 text-[14.5px] text-[#5A2A00]">
        <b>Live money.</b> Payments here use a real card through the executor running on your own computer. Flaire never holds the card number. A payment counts as paid only when the
        merchant or bank confirmed it.
      </div>
      {err && <ErrorNote message={err} />}

      <section className="rounded-[20px] bg-white border border-[#EFEBE4] px-[22px] py-5">
        <h2 className="font-display text-[18px] font-semibold">Payment executor</h2>
        <ul className="mt-2 divide-y divide-[#EFEBE4]">
          {(execs.data ?? []).map((e) => (
            <li key={e.id} className="py-3 flex items-center justify-between gap-3">
              <div>
                <div className="font-semibold">{e.name} <span className={`ms-2 text-xs px-2 py-0.5 rounded-full ${e.online ? 'bg-emerald-100 text-emerald-900' : 'bg-neutral-200 text-neutral-700'}`}>{e.status !== 'active' ? 'disabled' : e.online ? 'online' : 'offline'}</span></div>
                <div className="text-[13px] text-neutral-600">{e.card.nickname || 'Card'} {e.card.network || ''} {e.card.last4 ? `ending ${e.card.last4}` : ''}</div>
              </div>
              {e.status === 'active' && <button className="btn-secondary text-sm" onClick={() => api.post(`/executors/${e.id}/disable`).then(() => execs.refetch())}>Disable</button>}
            </li>
          ))}
          {(execs.data ?? []).length === 0 && <li className="py-3 text-[14px] text-neutral-500">No executor yet. Register the computer that will make payments.</li>}
        </ul>
        {created ? (
          <div className="mt-3 rounded-xl bg-[#F1E6FD] p-4 text-[13.5px]">
            <b>Copy these now. They are shown once.</b> Put them in the executor's environment on your own computer, not in chat or a repository.
            <pre className="mt-2 whitespace-pre-wrap break-all text-[12.5px]">{`FLAIRE_EXECUTOR_ID=${created.id}\nFLAIRE_EXECUTOR_KEY=${created.api_key}\nFLAIRE_SIGNING_SECRET=${created.signing_secret}`}</pre>
          </div>
        ) : (
          <form onSubmit={register} className="mt-3 grid grid-cols-2 sm:grid-cols-5 gap-2" autoComplete="off">
            <input className="input col-span-2" placeholder="Name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required />
            <input className="input" placeholder="Card nickname" value={form.card_nickname} onChange={(e) => setForm({ ...form, card_nickname: e.target.value })} />
            <input className="input" placeholder="Visa / Mastercard" value={form.card_network} onChange={(e) => setForm({ ...form, card_network: e.target.value })} />
            <input className="input" placeholder="Last 4" maxLength={4} inputMode="numeric" value={form.card_last4} onChange={(e) => setForm({ ...form, card_last4: e.target.value })} />
            <button className="btn-primary text-sm col-span-2 sm:col-span-5">Register executor</button>
          </form>
        )}
      </section>

      <section className="rounded-[20px] bg-white border border-[#EFEBE4] overflow-hidden">
        <h2 className="font-display text-[18px] font-semibold px-[22px] pt-5 pb-2">Live transactions</h2>
        {(jobs.data ?? []).length === 0 && <div className="px-[22px] pb-6 text-[14px] text-neutral-500">No live payments yet.</div>}
        <ul className="divide-y divide-[#EFEBE4]">
          {(jobs.data ?? []).map((j) => (
            <li key={j.id} className="px-[22px] py-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="font-semibold">{j.merchant} <span className="text-neutral-500 font-normal">{sar(j.amount)} approved</span></div>
                <span className={`text-xs px-2 py-0.5 rounded-full ${TONE[j.state] || 'bg-sky-100 text-sky-900'}`}>{j.state.replace(/_/g, ' ').toLowerCase()}</span>
              </div>
              <div className="text-[13px] text-neutral-600 mt-1">
                {j.merchant_amount_minor != null && <>Merchant charged {(j.merchant_amount_minor / 100).toFixed(2)} {j.merchant_currency}. </>}
                {j.merchant_ref && <>Reference {j.merchant_ref}. </>}
                {j.reserved ? 'Amount is reserved in the budget.' : 'Reservation released.'}
              </div>
              <div className="text-[12.5px] text-neutral-500 mt-1">{j.events.map((e) => e.state.toLowerCase().replace(/_/g, ' ')).join('  >  ')}</div>
              {j.state === 'UNKNOWN' && (
                <div className="mt-2 flex gap-2">
                  <button className="btn-secondary text-sm" onClick={() => resolve(j, 'PAYMENT_CONFIRMED')}>Bank shows it was charged</button>
                  <button className="btn-secondary text-sm" onClick={() => resolve(j, 'PAYMENT_DECLINED')}>Bank shows nothing</button>
                </div>
              )}
            </li>
          ))}
        </ul>
      </section>
    </div>
  )
}
