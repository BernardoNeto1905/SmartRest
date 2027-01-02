import { useEffect, useRef, useState } from 'react'
import { ticks } from '../lib/format.js'
import { Table } from './ui.jsx'

const PAD = { top: 14, right: 16, bottom: 26, left: 62 }

function useWidth() {
  const ref = useRef(null)
  const [width, setWidth] = useState(0)
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width))
    observer.observe(ref.current)
    return () => observer.disconnect()
  }, [])
  return [ref, width]
}

/** Gráfico com alternativa em tabela, legenda e dica ao passar o rato ou com as setas do teclado. */
function Frame({ label, height, count, xOf, tip, legend, table, children }) {
  const [ref, width] = useWidth()
  const [active, setActive] = useState(null)
  const [asTable, setAsTable] = useState(false)
  const inner = { width: Math.max(0, width - PAD.left - PAD.right), height: height - PAD.top - PAD.bottom }
  const at = active !== null && active < count ? active : null

  function point(event) {
    const x = event.clientX - event.currentTarget.getBoundingClientRect().left - PAD.left
    let best = 0
    for (let i = 1; i < count; i++) {
      if (Math.abs(xOf(i, inner) - x) < Math.abs(xOf(best, inner) - x)) best = i
    }
    setActive(best)
  }

  function onKeyDown(event) {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key]
    if (!step) return
    event.preventDefault()
    setActive((i) => Math.min(count - 1, Math.max(0, (i ?? (step > 0 ? -1 : count)) + step)))
  }

  const left = at === null ? 0 : PAD.left + xOf(at, inner)
  return (
    <div className="chart">
      <div className="chart-tools">
        {legend && (
          <ul className="legend">
            {legend.map(([name, color]) => <li key={name}><i style={{ background: color }} />{name}</li>)}
          </ul>
        )}
        <button className="link" onClick={() => setAsTable(!asTable)}>{asTable ? 'Ver gráfico' : 'Ver tabela'}</button>
      </div>
      <div ref={ref} className="chart-area" hidden={asTable}>
        {width > 0 && (
          <svg width={width} height={height} role="img" aria-label={label} tabIndex={0}
            onPointerMove={point} onPointerLeave={() => setActive(null)} onBlur={() => setActive(null)}
            onKeyDown={onKeyDown}>
            <g transform={`translate(${PAD.left},${PAD.top})`}>{children(inner, at)}</g>
          </svg>
        )}
        {at !== null && (
          <div className="tip" role="status"
            style={left > width / 2 ? { right: width - left + 12 } : { left: left + 12 }}>{tip(at)}</div>
        )}
      </div>
      {asTable && <Table tall caption={label} {...table} />}
    </div>
  )
}

function YAxis({ marks, y, width, format }) {
  return marks.map((v) => (
    <g key={v} transform={`translate(0,${y(v)})`}>
      <line x2={width} className="grid" />
      <text x={-10} dy="0.32em" textAnchor="end" className="axis">{format(v)}</text>
    </g>
  ))
}

function XAxis({ labels, xOf, inner }) {
  const every = Math.max(1, Math.ceil(labels.length / Math.max(1, Math.floor(inner.width / 76))))
  return labels.map((text, i) => i % every === 0 && (
    <text key={i} x={xOf(i, inner)} y={inner.height + 19} textAnchor="middle" className="axis">{text}</text>
  ))
}

/** Topo de coluna arredondado e base direita. */
function column(x, y, width, height) {
  const r = Math.min(4, width / 2, height)
  return `M${x},${y + height}v${r - height}q0,${-r} ${r},${-r}h${width - 2 * r}q${r},0 ${r},${r}v${height - r}z`
}

/** Colunas empilhadas. `series`: [{ name, color, values }]. */
export function Columns({ label, labels, tipLabels = labels, series, format, axisFormat = format, height = 250, table }) {
  const totals = labels.map((_, i) => series.reduce((sum, s) => sum + s.values[i], 0))
  const marks = ticks(0, Math.max(1, ...totals))
  const top = marks.at(-1)
  const xOf = (i, inner) => (i + 0.5) * inner.width / labels.length
  return (
    <Frame label={label} height={height} count={labels.length} xOf={xOf} table={table}
      legend={series.length > 1 && series.map((s) => [s.name, s.color])}
      tip={(i) => (
        <>
          <b>{tipLabels[i]}</b>
          {series.map((s) => <span key={s.name}><i style={{ background: s.color }} />{s.name}<strong>{format(s.values[i])}</strong></span>)}
        </>
      )}>
      {(inner, active) => {
        const y = (v) => inner.height * (1 - v / top)
        const width = Math.min(24, Math.max(1, inner.width / labels.length * 0.72))
        return (
          <>
            <YAxis marks={marks} y={y} width={inner.width} format={axisFormat} />
            {labels.map((_, i) => {
              let base = 0
              const last = series.findLastIndex((s) => s.values[i] > 0)
              return (
                <g key={i} opacity={active === null || active === i ? 1 : 0.5}>
                  {series.map((s, n) => {
                    if (!s.values[i]) return null
                    const bottom = y(base) - (base ? 2 : 0)
                    base += s.values[i]
                    const h = Math.max(1, bottom - y(base))
                    const x = xOf(i, inner) - width / 2
                    return n === last
                      ? <path key={s.name} d={column(x, bottom - h, width, h)} fill={s.color} />
                      : <rect key={s.name} x={x} y={bottom - h} width={width} height={h} fill={s.color} />
                  })}
                </g>
              )
            })}
            <XAxis labels={labels} xOf={xOf} inner={inner} />
          </>
        )
      }}
    </Frame>
  )
}

/** Linha única, com limites a tracejado. `limits`: [{ value, name }]. */
export function Line({ label, labels, values, color, format, limits = [], height = 220, tip, table }) {
  const all = [...values, ...limits.map((l) => l.value)]
  const marks = ticks(Math.min(...all), Math.max(...all))
  const [low, high] = [marks[0], marks.at(-1)]
  const xOf = (i, inner) => (values.length < 2 ? inner.width / 2 : i * inner.width / (values.length - 1))
  return (
    <Frame label={label} height={height} count={values.length} xOf={xOf} table={table}
      tip={(i) => <><b>{labels[i]}</b>{tip(i)}</>}>
      {(inner, active) => {
        const y = (v) => inner.height * (1 - (v - low) / (high - low))
        const end = values.length - 1
        return (
          <>
            <YAxis marks={marks} y={y} width={inner.width} format={format} />
            {limits.map((l) => (
              <g key={l.name} transform={`translate(0,${y(l.value)})`}>
                <line x2={inner.width} className="limit" />
                <text x={4} y={-5} className="axis">{l.name}</text>
              </g>
            ))}
            <path d={values.map((v, i) => `${i ? 'L' : 'M'}${xOf(i, inner).toFixed(1)},${y(v).toFixed(1)}`).join('')}
              fill="none" stroke={color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
            {active !== null && <line x1={xOf(active, inner)} x2={xOf(active, inner)} y2={inner.height} className="cross" />}
            {[end, active].map((i, n) => i !== null && (
              <circle key={n} cx={xOf(i, inner)} cy={y(values[i])} r="4.5" fill={color} className="ring" />
            ))}
            <text x="0" y={inner.height + 19} className="axis">{labels[0]}</text>
            {values.length > 1 && <text x={inner.width} y={inner.height + 19} textAnchor="end" className="axis">{labels[end]}</text>}
          </>
        )
      }}
    </Frame>
  )
}

/** Barras horizontais com o valor escrito. `rows`: [{ key, name, value, title }]. */
export function Bars({ rows, format, color = 'var(--series-1)' }) {
  const top = Math.max(...rows.map((r) => r.value), 0) || 1
  return (
    <ul className="bars">
      {rows.map((r) => (
        <li key={r.key} title={r.title}>
          <span className="bar-name">{r.name}</span>
          <span className="bar-track">
            <i style={{ width: `${r.value / top * 100}%`, background: color }} />
          </span>
          <span className="bar-value">{format(r.value)}</span>
        </li>
      ))}
    </ul>
  )
}
