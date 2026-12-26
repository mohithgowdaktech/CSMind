import { type FormEvent, type ReactNode, useEffect, useRef, useState } from 'react'
import { type Answer, type Audit, call, type Config, type DataStatus, type Evidence, type Me, type Overview, signIn, type Table, useRole } from './api'
import { Chart, DataTable, Lines } from './charts'
import { range, show, signed, unitOf, words } from './format'

const ROLES = [['executive', 'Executive: all regions, with cost and margin'], ['analyst', 'Analyst: all regions, no cost or margin'],
  ['manager-west', 'West manager: West only'], ['auditor', 'Auditor: adds the audit trail']]
const SUGGESTIONS = ['Why did West electronics revenue fall in Q3 2026?', 'How did the October 2026 Home promotion affect margin?',
  'Which products had the highest return rate since May 2026?', 'Who must approve a discount above 20%?']
const STATUS: Record<string, string> = { answered: 'Answered', partial: 'Partly answered', denied: 'Access refused', no_evidence: 'No evidence found', unverified: 'Not verified', clarify: 'Needs more detail', out_of_scope: 'Outside this data' }
type Tab = 'Ask' | 'Overview' | 'Data quality' | 'Audit'

function useLoad<T>(path: string, key: string) {
  const [state, setState] = useState<{ data?: T; error?: string }>({})
  useEffect(() => {
    let live = true
    setState({})
    call<T>(path).then(data => live && setState({ data }), (e: Error) => live && setState({ error: e.message }))
    return () => { live = false }
  }, [path, key])
  return state
}

export function App() {
  const [config, setConfig] = useState<Config>()
  const [identity, setIdentity] = useState('')
  const [me, setMe] = useState<Me>()
  const [error, setError] = useState('')
  const [tab, setTab] = useState<Tab>('Ask')

  const load = (who: string) => call<Me>('/v1/me').then(m => { setMe(m); setIdentity(who); setTab(t => t === 'Audit' && !m.audit ? 'Ask' : t); setError('') }, (e: Error) => setError(e.message))
  const pick = (role: string) => { useRole(role); return load(role) }
  useEffect(() => { call<Config>('/config').then(c => { setConfig(c); if (c.auth === 'dev') pick('executive') }, (e: Error) => setError(e.message)) }, [])

  if (!config || (config.auth === 'dev' && !me)) return <main className="centre">{error ? <p className="error" role="alert">{error}</p> : <p>Loading…</p>}</main>
  if (!me) return <SignIn config={config} done={load} error={error} />
  const tabs: Tab[] = ['Ask', 'Overview', 'Data quality', ...(me.audit ? ['Audit' as Tab] : [])]
  return <>
    <header>
      <div className="brand"><strong>CSMind Insight</strong><span>Harbour &amp; Pine retail, sample data</span></div>
      <nav aria-label="Main">{tabs.map(t => <button key={t} aria-current={t === tab ? 'page' : undefined} onClick={() => setTab(t)}>{t}</button>)}</nav>
      {config.auth === 'dev'
        ? <label className="role">View as <select value={identity} onChange={e => pick(e.target.value)}>{ROLES.map(([value, text]) => <option key={value} value={value}>{text}</option>)}</select></label>
        : <span className="role">{words(me.role)}, {me.scope}</span>}
    </header>
    {error && <p className="error" role="alert">{error}</p>}
    <main key={identity}>
      <div hidden={tab !== 'Ask'}><Ask me={me} /></div>
      {tab === 'Overview' && <OverviewPage identity={identity} me={me} />}
      {tab === 'Data quality' && <DataPage identity={identity} />}
      {tab === 'Audit' && <AuditPage identity={identity} />}
    </main>
  </>
}

function SignIn({ config, done, error }: { config: Config; done: (who: string) => Promise<void>; error: string }) {
  const [problem, setProblem] = useState(''), [busy, setBusy] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    setBusy(true); setProblem('')
    try { await signIn(config, String(form.get('email')), String(form.get('password'))); await done('user') } catch (e) { setProblem((e as Error).message) }
    setBusy(false)
  }
  return <main className="centre"><form className="signin" onSubmit={submit}>
    <h1>CSMind Insight</h1><p>Ask questions about a fictional retailer’s sales and business documents. All data is generated sample data.</p>
    <label>Email<input name="email" type="email" autoComplete="username" required /></label>
    <label>Password<input name="password" type="password" autoComplete="current-password" required /></label>
    {(problem || error) && <p className="error" role="alert">{problem || error}</p>}
    <button className="primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
  </form></main>
}

type Turn = { question: string; answer?: Answer; error?: string }

function Ask({ me }: { me: Me }) {
  const [turns, setTurns] = useState<Turn[]>([]), [text, setText] = useState(''), [thread, setThread] = useState(() => crypto.randomUUID())
  const busy = turns.some(t => !t.answer && !t.error), end = useRef<HTMLDivElement>(null)
  async function ask(question: string) {
    if (busy || question.trim().length < 3) return
    setText('')
    setTurns(t => [...t, { question }])
    const finish = (result: Partial<Turn>) => setTurns(t => t.map((turn, n) => n === t.length - 1 ? { ...turn, ...result } : turn))
    try { finish({ answer: await call<Answer>('/v1/ask', { question, thread_id: thread }) }) } catch (e) { finish({ error: (e as Error).message }) }
  }
  useEffect(() => { if (turns.length > 1) end.current?.scrollIntoView({ block: 'start' }) }, [turns.length])
  return <section className="ask">
    {!turns.length && <div className="intro">
      <h1>Ask about sales, stock, returns or policy</h1>
      <p><strong>This is a demo. Harbour &amp; Pine is a fictional retailer and its data is generated, not live.</strong> Questions about real companies are out of scope.</p>
      <p>Answers combine sales data with business documents and show the evidence for each figure. You can see {me.scope}{me.finance ? ', including margin' : ''}. Data runs from {range(me.coverage)}.</p>
      <div className="suggestions">{SUGGESTIONS.map(s => <button key={s} onClick={() => ask(s)}>{s}</button>)}</div>
    </div>}
    {turns.map((turn, n) => <article key={n} ref={n === turns.length - 1 ? end : undefined}>
      <h2>{turn.question}</h2>
      {turn.error && <p className="error" role="alert">{turn.error}</p>}
      {turn.answer ? <Result answer={turn.answer} turn={n} /> : !turn.error && <p className="quiet" role="status">Planning, gathering evidence and checking figures…</p>}
    </article>)}
    <form className="composer" onSubmit={e => { e.preventDefault(); ask(text) }}>
      <input aria-label="Question" placeholder={turns.length ? 'Ask a follow-up, such as "What about the East?"' : 'Ask a question'} maxLength={500} value={text} onChange={e => setText(e.target.value)} />
      <button className="primary" disabled={busy || text.trim().length < 3}>Ask</button>
      {turns.length > 0 && <button type="button" disabled={busy} onClick={() => { setTurns([]); setThread(crypto.randomUUID()) }}>New conversation</button>}
    </form>
  </section>
}

function Result({ answer, turn }: { answer: Answer; turn: number }) {
  const anchor = (id: string) => `evidence-${turn}-${id}`
  const cite = (line: string): ReactNode[] => line.split(/(\[[MDS]\d+\])/).map((part, n) => {
    const id = part.match(/^\[([MDS]\d+)\]$/)?.[1]
    return id ? <button key={n} className="cite" title="Show this evidence" onClick={() => {
      const card = document.getElementById(anchor(id))
      card?.scrollIntoView({ block: 'center' }); card?.focus({ preventScroll: true })
    }}>{id}</button> : part
  })
  const rules = answer.mode.planner === 'rules' && answer.mode.writer === 'template'
  return <>
    <p className={`status ${answer.status}`}>{STATUS[answer.status] ?? answer.status}</p>
    <div className="answer">{answer.answer.split('\n').map((line, n) => <p key={n}>{cite(line)}</p>)}</div>
    {answer.evidence.length > 0 && <><h3>{answer.status === 'no_evidence' ? 'Closest passages, not used in the answer' : answer.status === 'out_of_scope' ? 'Looked up, not used in the answer' : 'Evidence'}</h3><div className="evidence">{answer.evidence.map(item => <Card key={item.id} item={item} anchor={anchor(item.id)} />)}</div></>}
    <details className="run"><summary>How this was answered ({(answer.ms / 1000).toFixed(1)} s, {rules ? 'rules, no language model' : `${answer.tokens.input + answer.tokens.output} tokens`})</summary>
      <ol>{answer.trace.map((s, n) => <li key={n}><b>{s.step}</b> {s.task ?? ''} {s.by ? `by ${s.by}` : ''} {s.fallback ? `(fell back: ${s.fallback})` : ''} {s.status && s.status !== 'ok' ? s.status : ''} <span>{s.ms} ms</span></li>)}</ol>
      <p className="quiet">Data version {answer.snapshot}. Run {answer.run_id}.</p>
    </details>
  </>
}

function Card({ item, anchor }: { item: Evidence; anchor: string }) {
  const head = <h4><span className="tag">{item.id}</span> {item.label}</h4>
  if (item.status !== 'ok') return <section className="card" id={anchor} tabIndex={-1}>{head}<p>{item.error}</p></section>
  if (item.kind === 'document') return <section className="card" id={anchor} tabIndex={-1}>{head}<blockquote>{item.data.text}</blockquote>
    <p className="quiet">Page {item.data.page}, effective {item.data.date}. Relevance {item.data.score.toFixed(2)}.</p></section>
  const sql = <details><summary>SQL</summary>{item.data.statements.map((s, n) => <pre key={n}>{s.sql}{s.params.length ? `\n-- ${s.params.join(', ')}` : ''}</pre>)}</details>
  if (item.kind === 'sql') return <section className="card" id={anchor} tabIndex={-1}>{head}<div className="scroll"><table><thead><tr>{item.data.columns.map(c => <th key={c}>{c}</th>)}</tr></thead>
    <tbody>{item.data.rows.slice(0, 20).map((r, n) => <tr key={n}>{r.map((v, i) => <td key={i}>{v}</td>)}</tr>)}</tbody></table></div>{sql}</section>
  return <section className="card" id={anchor} tabIndex={-1}>{head}
    {item.data.dimensions.length ? <><Chart table={item.data} /><details><summary>Table</summary><DataTable table={item.data} /></details></> : <DataTable table={item.data} />}
    {sql}</section>
}

function Tile({ table, metric, label, lowerIsBetter }: { table: Table; metric: string; label: string; lowerIsBetter?: boolean }) {
  const row = table.rows[0], change = row[`${metric}_change`] as number | null, before = row[`${metric}_previous`] as number | null, unit = unitOf(metric)
  const good = change != null && (change > 0) !== Boolean(lowerIsBetter)
  const level = change != null && Math.abs(unit === 'percent' ? change : change / (before || 1)) < 0.0005
  return <div className="tile"><span>{label}</span><strong>{show(row[metric] as number, unit, true)}</strong>
    {level && <small className="quiet">No change on last year</small>}
    {!level && change != null && before != null && <small className={good ? 'good' : 'bad'}>{change > 0 ? '▲' : '▼'} {unit === 'percent' ? signed(change, unit) : `${Math.abs(change / before * 100).toFixed(1)}%`} on last year</small>}</div>
}

function OverviewPage({ identity, me }: { identity: string; me: Me }) {
  const { data, error } = useLoad<Overview>('/v1/overview', identity)
  if (!data) return <Pending error={error} />
  return <section>
    <h1>Last three months</h1><p className="quiet">{range(data.headline.period)}, {me.scope}.</p>
    <div className="tiles">{data.headline.metrics.map(m => <Tile key={m} table={data.headline} metric={m} label={data.labels[m]} lowerIsBetter={m === 'return_rate'} />)}
      <Tile table={data.stock} metric="out_of_stock_rate" label="Out-of-stock rate" lowerIsBetter /></div>
    <div className="panel"><h2>Revenue against target</h2><Lines rows={data.trend.rows} x="month" series={data.trend.metrics} unit="currency" labels={data.labels} />
      <details><summary>Table</summary><DataTable table={data.trend} /></details></div>
    <div className="panel"><h2>Revenue change by {data.breakdown.dimensions[0]}</h2><Chart table={data.breakdown} /><details><summary>Table</summary><DataTable table={data.breakdown} /></details></div>
  </section>
}

function DataPage({ identity }: { identity: string }) {
  const { data, error } = useLoad<DataStatus>('/v1/data', identity)
  if (!data) return <Pending error={error} />
  return <section><h1>Data quality</h1><p className="quiet">Current version {data.snapshot}. A batch is published only when every check passes.</p>
    {data.batches.map(b => <div className="panel" key={b.batch}><h2>{b.batch}</h2>
      <div className="scroll"><table><thead><tr><th>Table</th><th className="num">Rows</th><th className="num">Applied</th><th className="num">Rejected</th><th className="num">Out of date</th></tr></thead>
        <tbody>{Object.entries(b.tables).map(([name, c]) => <tr key={name}><td>{words(name)}</td><td className="num">{c.rows.toLocaleString()}</td><td className="num">{c.applied.toLocaleString()}</td><td className="num">{c.rejected}</td><td className="num">{c.ignored}</td></tr>)}</tbody></table></div>
      <p className="quiet">{b.documents.documents} documents loaded, {b.documents.embedded} passages embedded, {b.documents.blocked} blocked. {Object.values(b.checks).filter(Boolean).length} of {Object.keys(b.checks).length} checks passed.</p></div>)}
    <div className="panel"><h2>Rejected rows</h2><div className="scroll"><table><thead><tr><th>Batch</th><th>File</th><th className="num">Row or page</th><th>Reason</th></tr></thead>
      <tbody>{data.rejected.map((r, n) => <tr key={n}><td>{r.batch}</td><td>{r.source}</td><td className="num">{r.row}</td><td>{r.reason}</td></tr>)}</tbody></table></div></div>
  </section>
}

function AuditPage({ identity }: { identity: string }) {
  const { data, error } = useLoad<Audit>('/v1/audit', identity)
  if (!data) return <Pending error={error} />
  const broken = Object.entries(data.chains).filter(([, ok]) => !ok).map(([user]) => user)
  return <section><h1>Audit trail</h1>
    {broken.length ? <p className="error" role="alert">Records for {broken.join(', ')} have been altered or removed.</p> : <p className="quiet">All {Object.keys(data.chains).length} user chains are intact.</p>}
    <div className="scroll"><table><thead><tr><th>Time</th><th>User</th><th>Role</th><th>Question</th><th>Result</th><th className="num">Queries</th><th>Documents</th></tr></thead>
      <tbody>{data.entries.map(e => <tr key={e.run_id}><td>{new Date(e.at).toLocaleString('en-AU')}</td><td>{e.user}</td><td>{e.role}</td><td>{e.question}</td><td>{STATUS[e.status] ?? e.status}</td><td className="num">{e.sql?.length ?? 0}</td><td>{e.documents?.join(', ')}</td></tr>)}</tbody></table></div>
  </section>
}

const Pending = ({ error }: { error?: string }) => error ? <p className="error" role="alert">{error}</p> : <p className="quiet" role="status">Loading…</p>
