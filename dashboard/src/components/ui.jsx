import { useEffect, useRef } from 'react'

export const Loading = () => <p className="empty" role="status">A carregar…</p>

export function PageHead({ title, children }) {
  useEffect(() => { document.title = `${title} · SmartRest` }, [title])
  return <header className="page-head"><h1>{title}</h1>{children}</header>
}

export function Panel({ title, note, actions, className = '', children }) {
  return (
    <section className={`panel ${className}`}>
      {(title || actions) && (
        <div className="panel-head">
          <div><h2>{title}</h2>{note && <p className="note">{note}</p>}</div>
          {actions}
        </div>
      )}
      {children}
    </section>
  )
}

export function Failure({ error, retry }) {
  if (!error) return null
  return (
    <p className="failure" role="alert">
      {error.message} {retry && <button className="link" onClick={retry}>Tentar de novo</button>}
    </p>
  )
}

/** Mostra o conteúdo quando há dados, e o erro sem apagar os dados que já cá estavam. */
export function Loaded({ source, empty, children }) {
  const { data, error, loading, reload } = source
  return (
    <>
      <Failure error={error} retry={reload} />
      {data ? (empty?.(data) ? <p className="empty">{empty(data)}</p> : children(data)) : loading && <Loading />}
    </>
  )
}

export function Stat({ label, value, detail, hero }) {
  return (
    <div className={`stat ${hero ? 'hero' : ''}`}>
      <p className="stat-label">{label}</p>
      <p className="stat-value">{value}</p>
      {detail && <p className="stat-detail">{detail}</p>}
    </div>
  )
}

const ICON = { good: '✓', warning: '!', serious: '!', critical: '✕', neutral: '•' }
export function Tag({ tone = 'neutral', children }) {
  return <span className={`tag tone-${tone}`}><i aria-hidden="true">{ICON[tone]}</i>{children}</span>
}

export function Choice({ label, value, options, onChange }) {
  return (
    <div className="choice" role="group" aria-label={label}>
      {options.map(([key, text]) => (
        <button key={key} aria-pressed={key === value} onClick={() => onChange(key)}>{text}</button>
      ))}
    </div>
  )
}

/** `columns`: [título, célula(linha), "num" para alinhar números à direita]. */
export function Table({ columns, rows, rowKey, caption, tall }) {
  return (
    <div className={`table-wrap ${tall ? 'tall' : ''}`} tabIndex={tall ? 0 : undefined}>
      <table>
        {caption && <caption className="sr">{caption}</caption>}
        <thead><tr>{columns.map(([title, , kind]) => <th key={title} scope="col" className={kind}>{title}</th>)}</tr></thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={rowKey ? rowKey(row) : i}>
              {columns.map(([title, cell, kind]) => <td key={title} className={kind}>{cell(row)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function Dialog({ title, onClose, children }) {
  const ref = useRef(null)
  useEffect(() => { ref.current.showModal() }, [])
  return (
    <dialog ref={ref} onClose={onClose} aria-label={title}>
      <h2>{title}</h2>
      {children}
    </dialog>
  )
}
