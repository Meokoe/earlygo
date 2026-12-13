import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { api, resolveMapPoint } from './api.js'
import { mapInstructions, useStaticMap } from './useStaticMap.js'

export default function MapPickerDialog({ target, onClose }) {
  const dialogRef = useRef(null)
  const canvasRef = useRef(null)
  const pinRef = useRef(null)
  const searchForm = useRef(null)
  const searchInput = useRef(null)
  const matchesRef = useRef(null)
  const searchRequest = useRef(null)
  const confirmRequest = useRef(null)
  const [matches, setMatches] = useState([])
  const [selection, setSelection] = useState(null)
  const [status, setStatus] = useState(mapInstructions)
  const [searching, setSearching] = useState(false)
  const [confirming, setConfirming] = useState(false)

  useLayoutEffect(() => {
    const dialog = dialogRef.current
    const mobile = window.matchMedia('(max-width: 768px)')
    const viewport = window.visualViewport
    function fitVisibleViewport() {
      if (!viewport || !mobile.matches) return
      dialog.style.setProperty('--map-vp-top', viewport.offsetTop + 'px')
      dialog.style.setProperty('--map-vp-height', viewport.height + 'px')
    }

    dialog.showModal()
    fitVisibleViewport()
    viewport?.addEventListener('resize', fitVisibleViewport)
    viewport?.addEventListener('scroll', fitVisibleViewport)
    return () => {
      viewport?.removeEventListener('resize', fitVisibleViewport)
      viewport?.removeEventListener('scroll', fitVisibleViewport)
      searchRequest.current?.abort()
      confirmRequest.current?.abort()
      searchRequest.current = null
      confirmRequest.current = null
      if (dialog.open) dialog.close()
    }
  }, [])

  const map = useStaticMap({
    dialogRef, canvasRef, pinRef, matchesRef, confirmRequest,
    coordinates: target.coordinates, setStatus, setSelection,
  })

  useEffect(() => {
    if (target.coordinates || target.text.length < 2) return
    const timer = window.setTimeout(() => searchForm.current?.requestSubmit(), 0)
    return () => window.clearTimeout(timer)
  }, [target.coordinates, target.text])

  async function search(event) {
    event.preventDefault()
    const field = searchInput.current
    const query = field.value.trim()
    if (query.length < 2) return
    searchRequest.current?.abort()
    const request = new AbortController()
    searchRequest.current = request
    setSearching(true)
    setMatches([])
    setStatus('正在搜索地点…')
    try {
      const { data } = await api.get('/places/suggest', {
        params: { q: query.slice(0, 80) },
        signal: request.signal,
      })
      if (request.signal.aborted || field.value.trim() !== query || !dialogRef.current?.open) return
      const results = data.filter((row) => row.coordinates)
      setMatches(results)
      setStatus(results.length ? '选择地点可放大地图' : '没有查到可在地图上定位的地点')
    } catch {
      if (!request.signal.aborted) setStatus('地点搜索暂不可用，可直接在地图上选点')
    } finally {
      if (searchRequest.current === request) {
        searchRequest.current = null
        setSearching(false)
      }
    }
  }

  async function confirm() {
    if (!selection || confirmRequest.current) return
    const request = new AbortController()
    confirmRequest.current = request
    setConfirming(true)
    try {
      const hint = await resolveMapPoint(selection.point, 'amap', selection.exact, request.signal)
      if (request.signal.aborted || !dialogRef.current?.open) return
      dialogRef.current.close()
      target.onPick(hint)
    } catch {
      if (!request.signal.aborted) setStatus('没有查到该点的地址，请重新选点')
    } finally {
      if (confirmRequest.current === request) {
        confirmRequest.current = null
        setConfirming(false)
      }
    }
  }

  return createPortal(
    <dialog
      ref={dialogRef}
      className="map-dialog cloud-panel"
      aria-label="在地图选择地点"
      onClose={() => { if (!dialogRef.current?.open) onClose() }}
    >
      <div className="map-content">
        <div className="map-heading">
          <strong>在地图选择地点</strong>
          <button type="button" className="close-map" aria-label="关闭地图" autoFocus onClick={() => dialogRef.current.close()}>
            ×
          </button>
        </div>
        <form className="map-search" ref={searchForm} onSubmit={search}>
          <input
            ref={searchInput}
            type="search"
            className="cloud-input"
            aria-label="搜索地图"
            placeholder="搜索地标或地址"
            autoComplete="off"
            defaultValue={target.text}
          />
          <button type="submit" disabled={searching}>搜索</button>
        </form>
        <div className="map-matches" ref={matchesRef} hidden={!matches.length}>
          {matches.map((row, index) => (
            <button
              type="button"
              key={index}
              onClick={() => {
                setMatches([])
                map.current?.centerOn(row.coordinates)
              }}
            >
              {[row.name, row.district || row.city].filter(Boolean).join(' · ')}
            </button>
          ))}
        </div>
        <div className="map-view">
          <button
            ref={canvasRef}
            type="button"
            className="map-canvas"
            aria-label="选取地图位置，键盘按回车可选择地图中心"
          >
            <span className="map-pin" ref={pinRef} hidden />
          </button>
          <small className="map-attribution">高德地图</small>
          <div className="map-zoom">
            <button type="button" data-zoom="1" aria-label="放大地图" onClick={() => map.current?.zoomAt(1)}>+</button>
            <button type="button" data-zoom="-1" aria-label="缩小地图" onClick={() => map.current?.zoomAt(-1)}>−</button>
          </div>
        </div>
        <div className="map-footer">
          <small className="map-status" role="status">{status}</small>
          <button
            type="button"
            className="map-confirm"
            disabled={!selection || confirming}
            aria-busy={confirming || undefined}
            onClick={confirm}
          >
            使用此位置
          </button>
        </div>
      </div>
    </dialog>,
    document.body,
  )
}
