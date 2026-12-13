const emptyAccumulated = { known_low: '0', known_high: '0', unverified_node_ids: [] }
export const UNVERIFIED_COST = '未核实'

function decimalParts(value) {
  const [mantissa, exponent = '0'] = String(value).split(/[eE]/)
  const [integer, fraction = ''] = mantissa.split('.')
  return { coefficient: BigInt(integer + fraction), scale: fraction.length - Number(exponent) }
}

function alignedDecimals(first, second) {
  const decimals = [first, second].map(decimalParts)
  const scale = Math.max(...decimals.map((amount) => amount.scale))
  const [left, right] = decimals.map((amount) => (
    amount.coefficient * (10n ** BigInt(scale - amount.scale))
  ))
  return { left, right, scale }
}

function subtractAmount(first, second) {
  const { left, right, scale } = alignedDecimals(first, second)
  const value = left - right
  const sign = value < 0n ? '-' : ''
  const digits = String(value < 0n ? -value : value)
  if (scale === 0) return sign + digits
  const exponent = digits.length - 1 - scale
  if (scale < 0 || exponent < -6) {
    const significant = digits.length === 1 ? digits : digits[0] + '.' + digits.slice(1)
    return sign + significant + 'E' + (exponent >= 0 ? '+' : '') + exponent
  }
  const padded = digits.padStart(scale + 1, '0')
  return sign + padded.slice(0, -scale) + '.' + padded.slice(-scale)
}

function formatRange(low, high) {
  const { left, right } = alignedDecimals(low, high)
  return left === right ? `¥${low}` : `¥${low}–${high}`
}

export function formatCost(range) {
  if (!range) return UNVERIFIED_COST
  const amount = formatRange(range.low, range.high)
  return range.basis === 'estimate' ? amount + '（估价）' : amount
}

export function formatAccumulated(accumulated) {
  if (!accumulated) return UNVERIFIED_COST
  const { known_low: low, known_high: high, unverified_node_ids: unknown } = accumulated
  if (unknown.length && decimalParts(high).coefficient === 0n) return UNVERIFIED_COST
  const amount = formatRange(low, high)
  return unknown.length ? `${amount}（已知小计，另有${unknown.length}段未核实）` : amount
}

export function formatTotal(variant) {
  return formatAccumulated(variant?.nodes.at(-1)?.accumulated_cost)
}

export function costsInDepartureOrder(nodes) {
  const total = nodes.at(-1)?.accumulated_cost
  return [...nodes].reverse().map((node, index) => {
    // Each engine total includes the current node and everything after it.
    const downstream = nodes[nodes.length - index - 2]?.accumulated_cost ?? emptyAccumulated
    return {
      node,
      cumulative: {
        known_low: subtractAmount(total.known_low, downstream.known_low),
        known_high: subtractAmount(total.known_high, downstream.known_high),
        unverified_node_ids: total.unverified_node_ids.slice(downstream.unverified_node_ids.length).reverse(),
      },
    }
  })
}
