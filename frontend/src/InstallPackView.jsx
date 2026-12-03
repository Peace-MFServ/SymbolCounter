import React, { useState, useRef } from 'react'
import { apiFetch, downloadBlob, openBlob } from './api'
import { showToast } from './toast'
import { Topbar } from './Dashboard'

/* Install pack: the doors on a door schedule, pinned on the floor plans, as one PDF for the
   engineer fitting them. Only the doors on the schedule are looked for, nothing else is marked,
   and a door that is on no plan is said, in red. Nothing is kept: the files go after a day. */
export function InstallPackView({ onNavigate }) {
  const [sched, setSched] = useState(null)     // { token, name, doors }
  const [result, setResult] = useState(null)   // { names, doors, found, missing }
  const [busy, setBusy] = useState('')

  const sendSchedule = async file => {
    if (!file) return
    setBusy('schedule')
    try {
      const fd = new FormData(); fd.append('file', file)
      const r = await apiFetch('/install-pack/schedule', { method: 'POST', body: fd })
      setSched(r); setResult(null)
    } catch (err) { showToast(err.message, 'error') }
    setBusy('')
  }
  const sendPlans = async files => {
    if (!files?.length || !sched) return
    setBusy('plans')
    try {
      const fd = new FormData()
      for (const f of files) fd.append('files', f)
      setResult(await apiFetch(`/install-pack/${sched.token}/plans`, { method: 'POST', body: fd }))
    } catch (err) { showToast(err.message, 'error') }
    setBusy('')
  }
  const stem = (sched?.name || 'doors').replace(/\.(pdf|xlsx|xlsm|csv)$/i, '').replace(/[^\w .-]+/g, '')
  const download = async () => {
    setBusy('pdf')
    try { await downloadBlob(`/install-pack/${sched.token}/pdf`, `Install pack - ${stem}.pdf`) }
    catch (err) { showToast(err.message, 'error') }
    setBusy('')
  }
  const view = () => openBlob(`/install-pack/${sched.token}/pdf`).catch(err => showToast(err.message, 'error'))
  const restart = () => { setSched(null); setResult(null) }

  const missing = result ? result.doors.filter(d => !d.found) : []
  const found = result ? result.doors.filter(d => d.found) : []
  const sheetOf = pin => {
    const s = result.sheets.find(x => x.file === pin.file && x.page === pin.page) || {}
    const name = (s.name || '').replace(/\.pdf$/i, '')
    return [s.floor, name + (result.sheets.filter(x => x.file === pin.file).length > 1 ? ` p${pin.page}` : '')].filter(Boolean).join(' · ')
  }

  return (
    <>
      <Topbar onNavigate={onNavigate} active="install" />
      <div className="page-wrap ip-wrap">
        <div className="page-header">
          <div>
            <h1>Install pack</h1>
            <p className="lede">The doors on a door schedule, pinned on the floor plans for the engineer fitting them. Only the doors on the schedule are marked. Nothing is saved.</p>
          </div>
          <div className="spacer" />
          {sched && <button className="btn" onClick={restart}>Start again</button>}
        </div>

        <section className={`ip-step${sched ? ' done' : ''}`}>
          <div className="ip-step-head">
            <span className="ip-num">1</span>
            <div>
              <h2>Door schedule</h2>
              <p className="muted">Excel, .csv or PDF, such as the supplier's quote. The door numbers are read from it.</p>
            </div>
          </div>
          {!sched
            ? <Drop accept=".pdf,.xlsx,.xlsm,.csv" busy={busy === 'schedule'} onFiles={fs => sendSchedule(fs[0])}
                    text="Drop the door schedule here, or click to choose it" />
            : (
              <div className="ip-got">
                <div className="ip-got-line">
                  <strong>{sched.doors.length} doors</strong> read from <span className="mono">{sched.name}</span>
                  <Drop compact accept=".pdf,.xlsx,.xlsm,.csv" busy={busy === 'schedule'} onFiles={fs => sendSchedule(fs[0])} text="Use another schedule" />
                </div>
                <div className="ip-refs">{sched.doors.map(d => <span key={d.ref} className="ip-ref" title={d.info || ''}>{d.ref}</span>)}</div>
                <p className="muted">Check these are the doors. If one is missing or wrong, correct the schedule and upload it again.</p>
              </div>
            )}
        </section>

        <section className={`ip-step${sched ? '' : ' off'}${result ? ' done' : ''}`}>
          <div className="ip-step-head">
            <span className="ip-num">2</span>
            <div>
              <h2>Floor plans</h2>
              <p className="muted">PDF. Every sheet is searched for the doors above and nothing else.</p>
            </div>
          </div>
          {sched && (!result
            ? <Drop multiple accept=".pdf" busy={busy === 'plans'} onFiles={sendPlans}
                    text={busy === 'plans' ? 'Finding the doors on the plans' : 'Drop the floor plans here, or click to choose them'} />
            : (
              <div className="ip-got-line">
                <span>{result.names.join(', ')}</span>
                <Drop compact multiple accept=".pdf" busy={busy === 'plans'} onFiles={sendPlans} text="Use other plans" />
              </div>
            ))}
        </section>

        {result && (
          <section className="ip-step">
            <div className="ip-step-head">
              <span className="ip-num">3</span>
              <div>
                <h2>{found.length} of {result.doors.length} doors found on the plans</h2>
                <p className="muted">{missing.length ? `${missing.length} not found: they are listed in red at the top of the pack, so the engineer knows to ask.` : 'Every door on the schedule is pinned.'}</p>
              </div>
              <div className="spacer" />
              <button className="btn" onClick={view} disabled={!found.length}>Open the pack</button>
              <button className="btn btn-primary" onClick={download} disabled={!found.length || busy === 'pdf'}>
                {busy === 'pdf' ? <span className="spinner" /> : 'Download the PDF'}
              </button>
            </div>
            <div className="owner-card">
              <div className="job-table-scroll">
                <table className="job-table ip-table">
                  <thead><tr><th>Door</th><th>On the plans</th><th>Notes</th></tr></thead>
                  <tbody>
                    {[...missing, ...found].map(d => (
                      <tr key={d.ref} className={d.found ? '' : 'ip-missing'}>
                        <td className="mono ip-door">{d.ref}</td>
                        <td>{d.found ? d.pins.map((p, i) => <div key={i}>{sheetOf(p)}{p.printed !== d.ref ? <span className="muted"> · as {p.printed}</span> : null}</div>) : 'Not found'}</td>
                        <td className={d.note && d.found ? 'ip-warn' : 'muted'}>{d.found ? [d.note, d.info].filter(Boolean).join(' · ') : 'Check the drawings with the office'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </section>
        )}
      </div>
    </>
  )
}

function Drop({ onFiles, accept, multiple = false, busy = false, text, compact = false }) {
  const ref = useRef()
  const [over, setOver] = useState(false)
  const pick = () => !busy && ref.current.click()
  const onDrop = e => { e.preventDefault(); setOver(false); if (!busy) onFiles([...e.dataTransfer.files]) }
  const input = <input ref={ref} type="file" accept={accept} multiple={multiple} style={{ display: 'none' }}
                       onChange={e => { onFiles([...e.target.files]); e.target.value = '' }} />
  if (compact) return <><button className="btn btn-sm" onClick={pick} disabled={busy}>{busy ? <span className="spinner" /> : text}</button>{input}</>
  return (
    <div className={`drop-zone${over ? ' over' : ''}`} onClick={pick}
         onDragOver={e => { e.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)} onDrop={onDrop}>
      {busy ? <><span className="spinner" /> {text}</> : text}
      {input}
    </div>
  )
}
