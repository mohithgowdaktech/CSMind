import { useState } from 'react'
import type { Row, Table } from './api'
import { month, range, show, signed, unitOf, words } from './format'

const TIME = ['month', 'quarter']
const name = (row: Row, dimensions: string[]) => dimensions.map(d => month(String(row[d]))).join(' / ')

/** Picks the form from the shape of the data: a line over time, change bars for comparisons, otherwise bars. */
export function Chart({ table }: { table: Table }) {
  const time = table.dimensions.length === 1 && TIME.includes(table.dimensions[0])
  if (!table.dimensions.length || table.rows.length < 2) return null
  if (time) {
    const unit = unitOf(table.metrics[0])
    return <Lines rows={table.rows} x={table.dimensions[0]} series={table.metrics.filter(m => unitOf(m) === unit).slice(0, 3)} unit={unit} />
  }
  return table.previous_period ? <ChangeBars table={table} /> : <Bars table={table} />
}

function Bars({ table }: { table: Table }) {
  const metric = table.metrics[0], unit = unitOf(metric), rows = table.rows.slice(0, 12)
  const max = Math.max(...rows.map(r => Number(r[metric]) || 0)) || 1
  return <figure className="chart">
    <figcaption>{words(metric)}, {range(table.period)}</figcaption>
    {rows.map(row => <div className="bar-row" key={name(row, table.dimensions)} tabIndex={0}
      title={`${name(row, table.dimensions)}: ${show(Number(row[metric]), unit)}`}>
      <span className="bar-name">{name(row, table.dimensions)}</span>
      <span className="bar-track"><i className="bar" style={{ width: `${(Number(row[metric]) || 0) / max * 80}%` }} /><b>{show(row[metric] as number, unit, true)}</b></span>
    </div>)}
  </figure>
}

function ChangeBars({ table }: { table: Table }) {
  const metric = table.metrics[0], unit = unitOf(metric), key = `${metric}_change`
  const rows = table.rows.filter(r => r[key] != null).slice(0, 12)
  const max = Math.max(...rows.map(r => Math.abs(Number(r[key])))) || 1
  return <figure className="chart">
    <figcaption>Change in {words(metric).toLowerCase()} against {range(table.previous_period!)}</figcaption>
    {rows.map(row => {
      const value = Number(row[key]), width = `${Math.abs(value) / max * 34}%`
      return <div className="bar-row" key={name(row, table.dimensions)} tabIndex={0}
        title={`${name(row, table.dimensions)}: ${show(row[metric] as number, unit)}, was ${show(row[`${metric}_previous`] as number, unit)}`}>
        <span className="bar-name">{name(row, table.dimensions)}</span>
        <span className="change-track">
          <i className={`change ${value < 0 ? 'fall' : 'rise'}`} style={{ width }} />
          <b style={value < 0 ? { right: `calc(50% + ${width} + 6px)` } : { left: `calc(50% + ${width} + 6px)` }}>{signed(value, unit, true)}</b>
        </span>
      </div>
    })}
  </figure>
}

function ticks(max: number) {
  const rough = max / 3, power = 10 ** Math.floor(Math.log10(rough || 1))
  const step = [1, 2, 2.5, 5, 10].map(n => n * power).find(n => n >= rough) ?? power
  return Array.from({ length: Math.ceil(max / step) + 1 }, (_, n) => n * step)
}

export function Lines({ rows, x, series, unit, labels = {} }: { rows: Row[]; x: string; series: string[]; unit: string; labels?: Record<string, string> }) {
  const [active, setActive] = useState<number | null>(null)
  const W = 720, H = 240, left = 56, right = 28, top = 12, bottom = 28
  const values = rows.flatMap(r => series.map(s => Number(r[s]) || 0))
  const marks = ticks(Math.max(...values)), high = marks[marks.length - 1] || 1
  const px = (n: number) => left + n * (W - left - right) / Math.max(1, rows.length - 1)
  const py = (v: number) => H - bottom - v / high * (H - top - bottom)
  const label = (s: string) => labels[s] ?? words(s)
  const every = Math.ceil(rows.length / 8)
  return <figure className="chart">
    {series.length > 1 && <div className="legend">{series.map((s, n) => <span key={s}><i className={`key s${n + 1}`} />{label(s)}</span>)}</div>}
    <div className="plot">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${series.map(label).join(' and ')} by ${x}`}
        onMouseLeave={() => setActive(null)}
        onMouseMove={event => {
          const box = event.currentTarget.getBoundingClientRect()
          const at = ((event.clientX - box.left) / box.width * W - left) / ((W - left - right) / Math.max(1, rows.length - 1))
          setActive(Math.max(0, Math.min(rows.length - 1, Math.round(at))))
        }}>
        {marks.map(m => <g key={m}><line className="grid" x1={left} x2={W - right} y1={py(m)} y2={py(m)} /><text x={left - 8} y={py(m) + 4} textAnchor="end">{show(m, unit, true)}</text></g>)}
        {rows.map((r, n) => n % every === 0 && <text key={n} x={px(n)} y={H - 8} textAnchor="middle">{month(String(r[x]))}</text>)}
        {active !== null && <line className="cross" x1={px(active)} x2={px(active)} y1={top} y2={H - bottom} />}
        {series.map((s, n) => <g key={s}>
          <polyline className={`line s${n + 1}`} points={rows.map((r, i) => `${px(i)},${py(Number(r[s]) || 0)}`).join(' ')} />
          {active !== null && <circle className={`dot s${n + 1}`} cx={px(active)} cy={py(Number(rows[active][s]) || 0)} r={5} />}
        </g>)}
      </svg>
      {active !== null && <div className="tip" style={px(active) > W / 2 ? { right: `${(1 - px(active) / W) * 100 + 2}%` } : { left: `${px(active) / W * 100 + 2}%` }}>
        <strong>{month(String(rows[active][x]))}</strong>
        {series.map((s, n) => <div key={s}><i className={`key s${n + 1}`} />{label(s)} <b>{show(rows[active][s] as number, unit)}</b></div>)}
      </div>}
    </div>
  </figure>
}

export function DataTable({ table }: { table: Table }) {
  const compared = Boolean(table.previous_period)
  return <div className="scroll"><table>
    <thead><tr>{table.dimensions.map(d => <th key={d}>{words(d)}</th>)}{table.metrics.flatMap(m => [
      <th className="num" key={m}>{words(m)}</th>, ...(compared ? [<th className="num" key={`${m}p`}>Earlier</th>, <th className="num" key={`${m}c`}>Change</th>] : [])])}</tr></thead>
    <tbody>{table.rows.map((row, n) => <tr key={n}>{table.dimensions.map(d => <td key={d}>{month(String(row[d]))}</td>)}{table.metrics.flatMap(m => {
      const unit = unitOf(m), change = row[`${m}_change`] as number | null
      return [<td className="num" key={m}>{show(row[m] as number, unit)}</td>, ...(compared ? [
        <td className="num" key={`${m}p`}>{show(row[`${m}_previous`] as number, unit)}</td>,
        <td className="num" key={`${m}c`}>{change == null ? 'n/a' : signed(change, unit)}</td>] : [])]
    })}</tr>)}</tbody>
  </table></div>
}
