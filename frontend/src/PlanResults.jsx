import { transportModes as modes } from './transportModes.js'
import { costsInDepartureOrder, formatAccumulated, formatCost, formatTotal } from './planDisplay.js'
import PlanNodeDetails from './PlanNodeDetails.jsx'

const profiles = [
  { id: 'conservative', title: '稳妥方案' },
  { id: 'compact', title: '紧凑方案' },
]

const states = {
  ok: '已核实',
  partial: '部分核实',
  needs_input: '待确认地点',
  unavailable: '暂无可行方案',
}

function displayTime(value) {
  return value.slice(5, 16).replace('T', ' ')
}

function itineraryOptions(variants) {
  const options = []
  for (const variant of variants) {
    const serviceIndex = variant.nodes.findIndex((node) => node.service)
    const arrival = variant.nodes[serviceIndex]?.service.destination
    const connector = serviceIndex < 0 ? undefined
      : variant.nodes.slice(0, serviceIndex).findLast((node) => node.layer === 'local')
    const connectorMode = connector?.label.split(' / ')[0]
    const hotel = variant.nodes.find((node) => node.hotel)?.hotel.place
    const group = JSON.stringify([variant.mode, hotel?.id, arrival?.id, connectorMode])
    const matching = options.find((option) => option.group === group && !option.variants[variant.profile])
    if (matching) {
      matching.variants[variant.profile] = variant
    } else {
      const title = [modes[variant.mode] ?? variant.mode, arrival?.name, modes[connectorMode] ?? connectorMode, hotel?.name]
        .filter(Boolean).join(' · ')
      options.push({ group, key: group + ':' + options.length, title, variants: { [variant.profile]: variant } })
    }
  }
  return options
}

function NodeRemarks({ node }) {
  const { service, presentation } = node
  const flight = service?.mode === 'flight'
  const landingWait = node.layer === 'wait' && presentation?.title === '落地后额外等待'
  if (node.layer !== 'hotel' && !flight && !landingWait) return null
  const forecast = flight && service.provider_forecast_arrival
  const notes = presentation?.notes ?? []
  if (!forecast && notes.length === 0) return null
  return (
    <div className="mt-2 space-y-1 border-s border-white/20 ps-2 text-xs leading-relaxed text-muted">
      {forecast && (
        <p>计划到达 {displayTime(service.scheduled_arrival)} · 飞常准预测 {displayTime(forecast)}</p>
      )}
      {notes.map((note) => (
        <p key={note}>
          {note.replaceAll('调整锚点', '调整到达时间')
            .replaceAll('按计划到达推演', '接驳按计划到达时间安排')
            .replaceAll('按运行预计到达时刻推演', '接驳按预计到达时间安排')
            .replaceAll('；', '。')}
        </p>
      ))}
    </div>
  )
}

function TimelineNode({ node, cumulative }) {
  const [mode, ...lines] = node.label.split(' / ')
  const { from_place: from, to_place: to, service } = node
  const start = service?.scheduled_departure ?? node.latest_arrival
  const end = service?.scheduled_arrival ?? node.downstream_deadline
  let title = node.presentation?.title ?? node.label
  if (node.layer === 'anchor') title = '到达'
  else if (service) title = [modes[service.mode] ?? service.mode, service.number].join(' · ')
  else if (node.layer === 'local') title = modes[mode] ?? title

  return (
    <li className="plan-timeline-node break-words border-t border-white/10 py-3">
      <p className="text-sm font-semibold">
        {title}
        {node.planned_minutes > 0 && (
          <span className="ms-2 font-normal text-muted">{node.planned_minutes} 分钟</span>
        )}
        {node.layer === 'hotel' && node.presentation?.duration_basis === 'assumed' && (
          <span className="ms-2 text-xs font-normal text-muted">停靠时间为假设值</span>
        )}
      </p>
      <p className="mt-1 text-sm leading-relaxed text-muted">
        {from.name}{from.name !== to.name && <> → {to.name}</>}
      </p>
      {lines.length > 0 && <p className="mt-1 text-xs leading-relaxed text-muted">{lines.join(' · ')}</p>}
      <p className="mt-1 flex flex-wrap items-center gap-x-2 text-sm tabular-nums">
        <time dateTime={start}>{displayTime(start)}</time>
        {start !== end && <><span aria-hidden="true">–</span><time dateTime={end}>{displayTime(end)}</time></>}
      </p>
      <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-sm text-muted">
        {node.layer !== 'anchor' && (
          <span><span>单段</span> <strong className="font-semibold text-ink">{formatCost(node.cost_range)}</strong></span>
        )}
        <span><span>累计</span> <strong className="font-semibold text-ink">{formatAccumulated(cumulative)}</strong></span>
      </div>
      <PlanNodeDetails node={node} />
      <NodeRemarks node={node} />
    </li>
  )
}

function Timeline({ variant }) {
  const nodes = costsInDepartureOrder(variant.nodes)
  const start = variant.latest_departure ?? nodes[0].node.latest_arrival
  const service = variant.nodes.find((node) => node.service)?.service

  return (
    <div className="mt-3 min-w-0">
      <header className="space-y-1 pb-2">
        <p className="text-sm text-muted">
          {modes[variant.mode] ?? variant.mode}
          {service && (
            <span className="ms-2 rounded-full border border-white/20 px-2 py-0.5 font-semibold text-ink">{service.number}</span>
          )}
        </p>
        <p className="flex flex-wrap items-baseline gap-x-2 text-sm text-muted">
          <span>最晚出发</span>
          <time className="text-2xl font-bold tabular-nums text-ink" dateTime={start}>{displayTime(start)}</time>
        </p>
        <p className="text-sm text-muted">
          <span>行程费用</span> <strong className="font-semibold text-ink">{formatTotal(variant)}</strong>
        </p>
      </header>
      <ol className="mt-2">
        <li className="pb-3">
          <p className="text-sm font-semibold">起点 · {nodes[0].node.from_place.name}</p>
        </li>
        {nodes.map(({ node, cumulative }) => <TimelineNode key={node.id} node={node} cumulative={cumulative} />)}
      </ol>
    </div>
  )
}

function PlanIssues({ issues }) {
  if (!issues?.length) return null
  return (
    <details open className="mb-4 break-words rounded-xl border border-white/15 bg-canvas/60 px-3 py-2 text-sm text-muted">
      <summary className="cursor-pointer font-medium text-ink">查看 {issues.length} 项待核实信息</summary>
      <ul className="mt-1 list-disc space-y-1 ps-5">
        {issues.map((issue, index) => (
          <li key={index}>
            {issue === 'RAG: no_evidence' ? '部分环节缺少适用证据，可展开对应节点查看原因。' : issue}
          </li>
        ))}
      </ul>
    </details>
  )
}

export function PlanFeedback({ result }) {
  return (
    <section aria-label="规划状态" className="mt-4 text-sm text-muted">
      <p role="status" className="mb-1 font-medium text-ink">{states[result.status] ?? states.unavailable}</p>
      <p className="mb-2">
        {result.status === 'needs_input' ? '可在上方补充信息后继续规划。' : '可在上方修改地点或到达时间后重试。'}
      </p>
      <PlanIssues issues={result.issues} />
    </section>
  )
}

export default function PlanResults({ result, selectedItinerary, onSelectItinerary, onBack }) {
  const variants = result.variants.filter((variant) => variant.nodes.length > 0)
  if (!variants.length) return <PlanFeedback result={result} />
  const route = result.request
  const status = states[result.status] ?? '暂无可行方案'
  const options = itineraryOptions(variants)
  const selected = options.find((option) => option.key === selectedItinerary) ?? options[0]
  const shownProfiles = profiles.filter((profile) => selected.variants[profile.id])

  return (
    <section aria-labelledby="results-heading" className="relative">
      <div className="plan-return-bar">
        <button
          type="button"
          className="min-h-11 shrink-0 rounded-full border border-white/25 bg-canvas/75 px-4 text-sm font-semibold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus"
          onClick={onBack}
        >
          ← 返回修改行程
        </button>
      </div>
      <div className="plan-overview mb-5 min-w-0">
        <h2 id="results-heading" className="text-2xl font-bold">出行方案</h2>
        {route && (
          <p className="mt-1 break-words text-sm leading-relaxed text-muted">
            {route.origin.name} → {route.destination.name}
            <span className="ms-2 whitespace-nowrap">希望到达 <time dateTime={route.arrive_by}>{displayTime(route.arrive_by)}</time></span>
          </p>
        )}
        <p className="mt-1 text-sm text-muted">{status}</p>
      </div>

      {options.length > 1 && (
        <div className="mb-4 grid min-w-0 gap-1.5">
          <label htmlFor="result-itinerary" className="text-sm font-semibold">对比行程</label>
          <select
            id="result-itinerary"
            className="cloud-input"
            value={selected.key}
            onChange={(event) => onSelectItinerary(event.target.value)}
          >
            {options.map((option) => <option key={option.key} value={option.key}>{option.title}</option>)}
          </select>
        </div>
      )}
      <PlanIssues issues={result.issues} />
      <div className={shownProfiles.length === 2 ? 'grid items-start gap-4 md:grid-cols-2' : 'grid gap-4'}>
        {shownProfiles.map((profile) => (
          <article key={profile.id} data-profile={profile.id} className="cloud-panel min-w-0 px-5 py-6 sm:px-7 sm:py-8">
            <h3 className="text-xl font-bold">{profile.title}</h3>
            <Timeline variant={selected.variants[profile.id]} />
          </article>
        ))}
      </div>
    </section>
  )
}
