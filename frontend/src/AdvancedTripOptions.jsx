import { transportModes } from './transportModes.js'

const placeFields = [
  { name: 'originCity', label: '起点城市', placeholder: '自动识别' },
  { name: 'departureHub', label: '出发枢纽', placeholder: '自动选择车站或机场' },
  { name: 'destinationCity', label: '目的地城市', placeholder: '自动识别' },
  { name: 'arrivalHub', label: '到达枢纽', placeholder: '自动选择车站或机场' },
]

export default function AdvancedTripOptions({ fields, onChange, disabled }) {
  return (
    <details className="min-w-0 rounded-2xl border border-white/20 bg-canvas/[.45]" inert={disabled}>
      <summary className="min-h-11 cursor-pointer px-3 py-3 text-sm font-semibold text-ink">高级选项 · 选填</summary>
      <div className="grid gap-3 px-3 pb-3">
        <div className="grid grid-cols-2 gap-3">
          {placeFields.map(({ name, label, placeholder }) => (
            <label key={name} className="grid min-w-0 gap-1.5 text-sm font-semibold">
              {label}
              <input
                className="cloud-input"
                name={name}
                placeholder={placeholder}
                value={name.endsWith('Hub') ? fields[name]?.text ?? '' : fields[name]}
                onChange={onChange}
              />
            </label>
          ))}
        </div>

        <details className="min-w-0 rounded-xl border border-white/20">
          <summary className="min-h-11 cursor-pointer px-3 py-3 text-sm">
            可用方式（留空自动选择）
            {fields.allowedModes.length > 0 && (
              <span className="ml-1 text-muted">
                {fields.allowedModes.map((mode) => transportModes[mode]).join('、')}
              </span>
            )}
          </summary>
          <div className="grid grid-cols-2 gap-x-2 px-3 pb-2 sm:grid-cols-3" role="group" aria-label="可用方式">
            {Object.entries(transportModes).map(([mode, label]) => (
              <label key={mode} className="flex min-h-11 cursor-pointer items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  name="allowedModes"
                  value={mode}
                  checked={fields.allowedModes.includes(mode)}
                  onChange={onChange}
                  className="size-5 shrink-0 accent-focus"
                />
                {label}
              </label>
            ))}
          </div>
        </details>

        <label className="flex min-h-11 cursor-pointer items-center gap-3 text-sm">
          <input type="checkbox" name="highSpeedOnly" checked={fields.highSpeedOnly} onChange={onChange} className="size-5 shrink-0 accent-focus" />
          只坐高铁（G 字头）
        </label>
        <label className="flex min-h-11 cursor-pointer items-center gap-3 text-sm">
          <input type="checkbox" name="allowFallback" checked={fields.allowFallback} onChange={onChange} className="size-5 shrink-0 accent-focus" />
          允许使用其他方式
        </label>
      </div>
    </details>
  )
}
