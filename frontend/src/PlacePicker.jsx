import { useEffect, useId, useRef, useState } from 'react'
import { api, resolveMapPoint } from './api.js'
import './placePicker.css'

const closedList = { rows: [], note: '', active: -1 }

function stopSearch(state) {
  window.clearTimeout(state.timer)
  state.request?.abort()
}

export default function PlacePicker({
  side, label, placeholder, value, city, mode, disabled, onEdit, onCommit, onOpenMap,
}) {
  const inputId = useId()
  const listId = inputId + '-suggestions'
  const picker = useRef(null)
  const input = useRef(null)
  const state = useRef({ dirty: false, composing: false, selected: null })
  const settings = useRef({ city, mode, disabled })
  const location = useRef(null)
  const [initialText] = useState(value.text)
  const [list, setList] = useState(closedList)
  const [help, setHelp] = useState('')
  const [locating, setLocating] = useState(false)
  const expanded = !disabled && Boolean(list.rows.length || list.note)

  useEffect(() => {
    settings.current = { city, mode, disabled }
    if (disabled) stopSearch(state.current)
  }, [city, mode, disabled])

  useEffect(() => {
    const field = input.current
    if (field && document.activeElement !== field && field.value.trim() !== value.text) {
      field.value = value.text
      state.current.dirty = false
      state.current.selected = null
    }
  }, [value.text])

  useEffect(() => {
    const entry = state.current
    return () => {
      stopSearch(entry)
      location.current?.abort()
    }
  }, [])

  function closeList() {
    stopSearch(state.current)
    setList(closedList)
  }

  function search() {
    closeList()
    const field = input.current
    const keyword = field.value.trim()
    if (keyword.length < 2 || disabled) return

    state.current.timer = window.setTimeout(async () => {
      const request = new AbortController()
      state.current.request = request
      const current = () => !request.signal.aborted && !settings.current.disabled
        && field.isConnected && document.activeElement === field && field.value.trim() === keyword
      try {
        const { data: rows } = await api.get('/places/suggest', {
          params: { q: keyword.slice(0, 80), kind: 'place', city: settings.current.city || undefined },
          signal: request.signal,
        })
        const missing = settings.current.mode === 'cache'
          ? '回放未收录此地点，可保留输入'
          : '没有匹配地点，可保留输入'
        if (current()) setList({ rows, note: rows.length ? '' : missing, active: -1 })
      } catch {
        if (current()) setList({ ...closedList, note: '地点建议暂不可用，可保留输入' })
      }
    }, 430)
  }

  function edited() {
    state.current.selected = null
    state.current.dirty = true
    onEdit(side)
    search()
  }

  function commitText() {
    if (!state.current.dirty) return
    state.current.dirty = false
    onCommit(side, { text: input.current.value.trim() })
  }

  function selectPlace(hint, row = null) {
    if (!input.current?.isConnected || settings.current.disabled) return
    input.current.value = hint.text
    state.current.selected = row
    state.current.dirty = false
    closeList()
    onCommit(side, hint)
  }

  function choose(row) {
    selectPlace({ text: row.name, match_id: row.id, city: row.city }, row)
  }

  function handleKeyDown(event) {
    if (event.nativeEvent.isComposing || state.current.composing) return
    if (event.key === 'Escape') closeList()
    if ((event.key === 'ArrowDown' || event.key === 'ArrowUp') && expanded && list.rows.length) {
      event.preventDefault()
      const step = event.key === 'ArrowDown' ? 1 : -1
      const previous = list.active < 0 && step < 0 ? 0 : list.active
      const active = (previous + step + list.rows.length) % list.rows.length
      setList({ ...list, active })
      document.getElementById(listId + '-' + active)?.scrollIntoView({ block: 'nearest' })
    }
    if (event.key === 'Enter') {
      event.preventDefault()
      if (expanded && list.active >= 0) choose(list.rows[list.active])
      else {
        closeList()
        commitText()
      }
    }
  }

  function handleBlur(event) {
    const next = event.relatedTarget
    if (event.target === input.current) {
      closeList()
      if (!next?.closest('.location-actions, .map-dialog')) commitText()
    } else if (event.target.closest('.location-actions')
      && !picker.current.contains(next) && !next?.closest('.map-dialog')) {
      commitText()
    }
  }

  function openMap() {
    if (disabled) return
    if (mode !== 'live') {
      setHelp('地图选点需切换到实时数据')
      return
    }
    const text = input.current.value.trim()
    const selected = state.current.selected
    const selectedCoordinates = selected?.name === text && selected.id === value.match_id
      ? selected.coordinates
      : null
    const coordinates = selectedCoordinates || (state.current.dirty ? null : value.coordinates)
    onOpenMap({ text, coordinates, onPick: selectPlace })
  }

  function locate() {
    if (disabled || location.current) return
    if (mode !== 'live') {
      setHelp('当前位置需切换到实时数据')
      return
    }
    if (!navigator.geolocation) {
      setHelp('浏览器无法定位，可输入出发地')
      return
    }
    const request = new AbortController()
    location.current = request
    setLocating(true)
    setHelp('正在定位…')

    function finish() {
      if (location.current === request) {
        location.current = null
        if (!request.signal.aborted) setLocating(false)
      }
    }

    navigator.geolocation.getCurrentPosition(async ({ coords }) => {
      if (request.signal.aborted) return
      try {
        const place = await resolveMapPoint(
          [coords.longitude, coords.latitude], 'gps', coords.accuracy <= 35, request.signal,
        )
        if (!request.signal.aborted && !input.current?.closest('[inert]')) selectPlace(place)
        if (!request.signal.aborted) setHelp('')
      } catch {
        if (!request.signal.aborted) setHelp('没有查到当前位置，可在地图选点或输入出发地')
      } finally {
        finish()
      }
    }, () => {
      if (!request.signal.aborted) setHelp('定位未完成，请检查定位权限或输入出发地')
      finish()
    }, { enableHighAccuracy: true, timeout: 9000, maximumAge: 0 })
  }

  return (
    <div className="location-picker" ref={picker} onBlur={handleBlur}>
      <div className="location-label">
        <label htmlFor={inputId}>{label}</label>
        <div className="location-actions">
          <button type="button" className="open-map" disabled={disabled} onClick={openMap}>地图选点</button>
          {side === 'origin' && (
            <button type="button" className="locate-me" disabled={disabled || locating} onClick={locate}>
              当前定位
            </button>
          )}
        </div>
      </div>
      <input
        ref={input}
        id={inputId}
        name={side}
        className="cloud-input"
        required
        placeholder={placeholder}
        defaultValue={initialText}
        autoComplete="off"
        role="combobox"
        aria-autocomplete="list"
        aria-expanded={expanded}
        aria-controls={listId}
        aria-activedescendant={expanded && list.active >= 0 ? listId + '-' + list.active : undefined}
        onChange={() => { if (!state.current.composing) edited() }}
        onFocus={() => {
          if (!state.current.selected && (state.current.dirty || (!value.match_id && !value.coordinates))) search()
        }}
        onKeyDown={handleKeyDown}
        onCompositionStart={() => { state.current.composing = true; closeList() }}
        onCompositionEnd={() => { state.current.composing = false; edited() }}
      />
      <ul id={listId} role="listbox" hidden={!expanded}>
        {list.rows.map((row, index) => {
          const address = [...new Set([row.district || row.city, row.address].filter(Boolean))].join(' · ')
          return (
            <li
              id={listId + '-' + index}
              key={listId + '-' + index}
              role="option"
              aria-selected={list.active === index}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => choose(row)}
            >
              <strong>{row.name}</strong>
              {address && <small>{address}</small>}
            </li>
          )
        })}
        {list.note && <li className="place-note" role="status">{list.note}</li>}
      </ul>
      <small className="location-help" role="status" hidden={!help}>{help}</small>
    </div>
  )
}
