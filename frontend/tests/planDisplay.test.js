import { costsInDepartureOrder, formatAccumulated, formatCost, formatTotal } from '../src/planDisplay.js'
import snapshot from './replay-a-costs.json'

const { describe, expect, it } = globalThis

function accumulated(low, high = low, unknown = []) {
  return { known_low: low, known_high: high, unverified_node_ids: unknown }
}

describe('formatCost', () => {
  it.each([
    [{ low: '18', high: '18', basis: 'estimate', note: '额外说明' }, '¥18（估价）'],
    [{ low: '119.5', high: '119.5', basis: 'fare' }, '¥119.5'],
    [null, '未核实'],
    [{ low: '0', high: '0', basis: 'free' }, '¥0'],
    [{ low: '18.00', high: '21.75', basis: 'estimate' }, '¥18.00–21.75（估价）'],
  ])('formats a segment %#', (cost, expected) => {
    expect(formatCost(cost)).toBe(expected)
  })
})

describe('formatAccumulated', () => {
  it.each([
    [accumulated('178.5'), '¥178.5'],
    [accumulated('178.5', '178.5', ['hotel']), '¥178.5（已知小计，另有1段未核实）'],
    [accumulated('0.0', '0.0', ['rail', 'hotel']), '未核实'],
    [accumulated('16.00', '21.75'), '¥16.00–21.75'],
    [accumulated('18.0', '18.00'), '¥18.0'],
  ])('formats an accumulated amount %#', (cost, expected) => {
    expect(formatAccumulated(cost)).toBe(expected)
  })
})

describe('formatTotal', () => {
  it.each([
    [[accumulated('7'), accumulated('178.5')], '¥178.5'],
    [[accumulated('0'), accumulated('178.5', '178.5', ['hotel'])], '¥178.5（已知小计，另有1段未核实）'],
    [[accumulated('0', '0', ['flight'])], '未核实'],
    [[accumulated('0')], '¥0'],
  ])('formats a plan header %#', (costs, expected) => {
    const variant = { nodes: costs.map((cost) => ({ accumulated_cost: cost })) }
    expect(formatTotal(variant)).toBe(expected)
  })
})

describe('A replay snapshot', () => {
  it('includes six variants and 54 nodes', () => {
    expect(snapshot.variants).toHaveLength(6)
    expect(snapshot.variants.flatMap((variant) => variant.nodes)).toHaveLength(54)
  })

  for (const variant of snapshot.variants) {
    it(`${variant.hotel} · ${variant.profile} · ${variant.service}`, () => {
      const nodes = [...variant.nodes].reverse()
      const actual = costsInDepartureOrder(nodes).map(({ node, cumulative }) => ({
        label: node.label,
        segment: node.layer === 'anchor' ? null : formatCost(node.cost_range),
        cumulative: formatAccumulated(cumulative),
        unverified_count: cumulative.unverified_node_ids.length,
      }))
      const expected = variant.nodes.map(({ label, segment, cumulative, unverified_count }) => (
        { label, segment, cumulative, unverified_count }
      ))
      expect(actual).toEqual(expected)
      expect(formatTotal({ nodes })).toBe(variant.total)
      expect(actual.at(-1).unverified_count).toBe(variant.total_unverified_count)
    })
  }
})
