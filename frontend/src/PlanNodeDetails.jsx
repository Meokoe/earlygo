import { UNVERIFIED_COST } from './planDisplay.js'

const providerNames = {
  amap: '高德',
  rail: '12306',
  flight: '飞常准',
  engine: '规划规则',
  planner: '规划规则',
  user: '用户输入',
}

const flagReasons = {
  wait_time_unknown: '叫车等待时间未核实。',
  operating_window_unverified: '目标时刻的公交或地铁运营窗口未核实。',
  duration_time_basis_unverified: '耗时为查询时刻路况估算，非目标时刻。',
}

function safeLink(value) {
  if (!value) return null
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : null
  } catch {
    return null
  }
}

function sourceLabel(source) {
  const name = (providerNames[source.provider] ?? source.provider) + ' / ' + source.tool
  return source.field ? name + ' · ' + source.field : name
}

function SourceLink({ href, children }) {
  return (
    <a className="text-focus underline underline-offset-2" href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  )
}

export default function PlanNodeDetails({ node }) {
  const { precision, flags, reasons: uncertaintyReasons } = node.uncertainty
  const conditional = node.status === 'conditional' || flags.length > 0 || precision === 'area_estimate'
  const unverified = node.cost_range == null
  const reasons = [...uncertaintyReasons]
  if (precision === 'area_estimate') reasons.push('地点按片区或地标估算，最后一公里请确认具体入口。')
  if (node.cost_range?.note) reasons.push(node.cost_range.note)
  if (unverified) reasons.push('本段费用缺少可核实的来源，暂未计入累计。')
  if (conditional && reasons.length === 0) {
    reasons.push(...(flags.length ? flags.map((flag) => flagReasons[flag] ?? flag) : ['上游信息仍待确认。']))
  }

  const labels = [...new Set([...node.source, node.cost_source].filter(Boolean).map(sourceLabel))]
  const link = safeLink(node.deep_link)
  const evidence = node.evidence ?? []
  if (!labels.length && !link && !reasons.length && !evidence.length) return null

  return (
    <div className="plan-node-meta relative mt-2 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
      {(labels.length > 0 || link) && (
        <details className="plan-source">
          <summary
            aria-label="查看数据来源"
            title="查看数据来源"
            className="plan-source-trigger grid size-6 cursor-pointer place-items-center rounded-full border border-white/30 font-semibold text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus"
          >
            <span aria-hidden="true">!</span>
          </summary>
          <div className="plan-source-popup min-w-0 break-words rounded-xl border border-white/20 bg-[#1c1f24] px-3 py-2 leading-relaxed">
            <strong className="font-semibold text-ink">数据来源</strong>
            {labels.length > 0 && (
              <ul className="mt-1 list-disc space-y-1 ps-4">
                {labels.map((label) => <li key={label}>{label}</li>)}
              </ul>
            )}
            {link && <div className="mt-1"><SourceLink href={link}>查询来源</SourceLink></div>}
          </div>
        </details>
      )}
      {conditional && <span className="rounded-full bg-[#392b1f] px-2 py-0.5 font-semibold text-[#f2c289]">有条件</span>}
      {unverified && <span className="rounded-full bg-[#392326] px-2 py-0.5 font-semibold text-[#ffaaa9]">{UNVERIFIED_COST}</span>}
      {(reasons.length > 0 || evidence.length > 0) && (
        <details className="min-w-0 open:basis-full">
          <summary className="w-fit cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus">查看原因</summary>
          <ul className="mt-1 list-disc space-y-1 break-words ps-4 leading-relaxed">
            {[...new Set(reasons)].map((reason) => <li key={reason}>{reason}</li>)}
            {evidence.map((hit, index) => {
              const href = safeLink(hit.source_url)
              return (
                <li key={index}>
                  {href ? <SourceLink href={href}>{hit.title}</SourceLink> : hit.title}
                  {hit.snippet && <> · {hit.snippet}</>}
                </li>
              )
            })}
          </ul>
        </details>
      )}
    </div>
  )
}
