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
    </li>
  )
}

function Timeline({ variant }) {
  const nodes = costsInDepartureOrder(variant.nodes)
  const start = variant.latest_departure ?? nodes[0].node.latest_arrival

  return (
    <div className="mt-3 min-w-0">
      <p className="text-sm text-muted">{modes[variant.mode] ?? variant.mode}</p>
      <p className="mt-1 text-sm text-muted">
        <span>行程费用</span> <strong className="font-semibold text-ink">{formatTotal(variant)}</strong>
      </p>
      <ol className="mt-2">
        <li className="pb-3">
          <p className="text-sm font-semibold">起点 · {nodes[0].node.from_place.name}</p>
          <p className="mt-1 text-sm text-muted">
            最晚出发 <time className="font-semibold tabular-nums text-ink" dateTime={start}>{displayTime(start)}</time>
          </p>
        </li>
        {nodes.map(({ node, cumulative }) => <TimelineNode key={node.id} node={node} cumulative={cumulative} />)}
      </ol>
    </div>
  )
}

export function PlanIssues({ issues }) {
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

export default function PlanResults({ result, onBack }) {
  const variants = result.variants.filter((variant) => variant.nodes.length > 0)
  const route = result.request
  const status = states[result.status] ?? '暂无可行方案'

  return (
    <section aria-labelledby="results-heading">
      <div className="mb-5 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 id="results-heading" className="text-2xl font-bold">出行方案</h2>
          {route && (
            <p className="mt-1 break-words text-sm leading-relaxed text-muted">
              {route.origin.name} → {route.destination.name}
              <span className="ms-2 whitespace-nowrap">希望到达 <time dateTime={route.arrive_by}>{displayTime(route.arrive_by)}</time></span>
            </p>
          )}
          <p className="mt-1 text-sm text-muted">{status}</p>
        </div>
        <button
          type="button"
          className="min-h-11 shrink-0 rounded-full border border-white/25 bg-canvas/75 px-4 text-sm font-semibold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus"
          onClick={onBack}
        >
          ← 返回修改
        </button>
      </div>

      <PlanIssues issues={result.issues} />
      {variants.length ? (
        <div className="grid items-start gap-4 md:grid-cols-2">
          {profiles.map((profile) => {
            const [first, ...alternatives] = variants.filter((variant) => variant.profile === profile.id)
            return (
              <article key={profile.id} data-profile={profile.id} className="cloud-panel min-w-0 px-5 py-6 sm:px-7 sm:py-8">
                <h3 className="text-xl font-bold">{profile.title}</h3>
                {first ? <Timeline variant={first} /> : <p className="mt-3 text-sm text-muted">暂无此类方案</p>}
                {alternatives.length > 0 && (
                  <details className="mt-2 border-t border-white/10 pt-2">
                    <summary className="min-h-11 cursor-pointer py-3 text-sm text-muted">
                      其他备选（{alternatives.length}）
                    </summary>
                    {alternatives.map((variant, index) => (
                      <section key={index} className="border-t border-white/10 pt-1">
                        <Timeline variant={variant} />
                      </section>
                    ))}
                  </details>
                )}
              </article>
            )
          })}
        </div>
      ) : (
        <div className="cloud-panel px-5 py-6 sm:px-8">
          <p className="text-sm">{result.status === 'needs_input' ? '请返回修改，补充更具体的地点。' : '请返回修改地点或到达时间。'}</p>
        </div>
      )}
    </section>
  )
}
