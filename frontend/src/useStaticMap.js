import { useEffect, useRef } from 'react'
import { api } from './api.js'

const MAP_WIDTH = 760
const MAP_HEIGHT = 420
const FRAME_WIDTH = 1024
const FRAME_HEIGHT = 768

function offsetPoint([lon, lat], x, y, zoom) {
  const scale = 512 * 2 ** zoom
  const worldY = Math.asinh(Math.tan(lat * Math.PI / 180)) - 2 * Math.PI * y / scale
  const resultLon = ((lon + x * 360 / scale + 540) % 360) - 180
  const resultLat = Math.atan(Math.sinh(worldY)) * 180 / Math.PI
  return [resultLon, Math.max(-85, Math.min(85, resultLat))]
}

function offsetPixels([lon, lat], [targetLon, targetLat], zoom) {
  const scale = 512 * 2 ** zoom
  const x = (((targetLon - lon + 540) % 360) - 180) * scale / 360
  const y = (Math.asinh(Math.tan(lat * Math.PI / 180))
    - Math.asinh(Math.tan(targetLat * Math.PI / 180))) * scale / (2 * Math.PI)
  return [x, y]
}

const boundedZoom = (value) => Math.min(17, Math.max(3, value))

export function mapInstructions() {
  return window.matchMedia('(pointer: coarse)').matches
    ? '单指拖动，双指缩放，轻点选点'
    : '拖动地图，滚轮缩放，点击选点'
}

export function useStaticMap({
  dialogRef, canvasRef, pinRef, matchesRef, confirmRequest, coordinates, setStatus, setSelection,
}) {
  const map = useRef(null)

  useEffect(() => {
    const dialog = dialogRef.current
    const canvas = canvasRef.current
    const pin = pinRef.current
    const pointers = new Map()
    const listeners = new AbortController()
    let center = coordinates || [104, 35]
    let zoom = coordinates ? 16 : 3
    let selection, gesture, frame, timer
    let frameRequest = 0
    let moved = false

    function viewport() {
      const bounds = canvas.getBoundingClientRect()
      const scale = Math.max(bounds.width / MAP_WIDTH, bounds.height / (FRAME_HEIGHT - 160))
      return { bounds, scale, width: bounds.width / scale, height: bounds.height / scale }
    }

    function localPoint([x, y]) {
      const { bounds, scale } = viewport()
      return [(x - bounds.left - bounds.width / 2) / scale, (y - bounds.top - bounds.height / 2) / scale]
    }

    function paint() {
      const view = viewport()
      if (frame) {
        const [x, y] = offsetPixels(center, frame.center, zoom)
        frame.image.style.width = FRAME_WIDTH * view.scale + 'px'
        const translate = [x / FRAME_WIDTH * 100 - 50, y / FRAME_HEIGHT * 100 - 50]
        frame.image.style.transform = 'translate(' + translate.join('%, ') + '%) scale(' + 2 ** (zoom - frame.zoom) + ')'
      }
      pin.hidden = !selection
      if (selection) {
        const [x, y] = offsetPixels(center, selection.point, zoom)
        pin.style.left = x / view.width * 100 + 50 + '%'
        pin.style.top = y / view.height * 100 + 50 + '%'
      }
    }

    function needsFrame() {
      if (!frame || Math.abs(zoom - frame.zoom) >= 0.5) return true
      const [x, y] = offsetPixels(center, frame.center, zoom)
      const scale = 2 ** (zoom - frame.zoom)
      const { width, height } = viewport()
      return Math.abs(x) + width / 2 > FRAME_WIDTH * scale / 2 - 28
        || Math.abs(y) + height / 2 > FRAME_HEIGHT * scale / 2 - 28
    }

    function loadFrame() {
      if (!dialog.open || !needsFrame()) return
      const view = { center, zoom: Math.round(zoom), image: new Image() }
      const request = ++frameRequest
      const params = { lon: center[0].toFixed(6), lat: center[1].toFixed(6), zoom: view.zoom }
      view.image.alt = '高德地图'
      view.image.draggable = false
      if (!frame) setStatus('地图加载中…')
      view.image.onload = () => {
        if (request !== frameRequest || !dialog.open) return
        frame?.image.remove()
        frame = view
        paint()
        canvas.prepend(view.image)
        if (!selection && matchesRef.current?.hidden) setStatus(mapInstructions())
      }
      view.image.onerror = () => {
        if (request === frameRequest) setStatus('暂时无法加载更多地图，可搜索地点或重试')
      }
      view.image.src = api.getUri({ url: '/places/map', params })
    }

    function scheduleFrame() {
      window.clearTimeout(timer)
      if (!pointers.size && needsFrame()) timer = window.setTimeout(loadFrame, 270)
    }

    function mark(x, y) {
      if (!frame || confirmRequest.current) return
      selection = { point: offsetPoint(center, x, y, zoom), exact: zoom >= 15 }
      paint()
      setSelection(selection)
      setStatus('已选点，点击「使用此位置」')
    }

    function zoomAt(delta, x = 0, y = 0) {
      if (!frame) return
      const next = boundedZoom(zoom + delta)
      if (next === zoom) return
      center = offsetPoint(offsetPoint(center, x, y, zoom), -x, -y, next)
      zoom = next
      paint()
      scheduleFrame()
    }

    function centerOn(point) {
      center = point
      zoom = 16
      selection = null
      setSelection(null)
      paint()
      window.clearTimeout(timer)
      loadFrame()
    }

    function geometry() {
      const [first, second] = pointers.values()
      if (!second) return { midpoint: first, distance: 1 }
      return {
        midpoint: [(first[0] + second[0]) / 2, (first[1] + second[1]) / 2],
        distance: Math.max(1, Math.hypot(first[0] - second[0], first[1] - second[1])),
      }
    }

    function startGesture() {
      const start = geometry()
      gesture = { ...start, zoom, anchor: offsetPoint(center, ...localPoint(start.midpoint), zoom) }
    }

    const events = { signal: listeners.signal }
    canvas.addEventListener('pointerdown', (event) => {
      if (!frame || event.button !== 0 || pointers.size >= 2) return
      moved = pointers.size > 0
      pointers.set(event.pointerId, [event.clientX, event.clientY])
      startGesture()
      window.clearTimeout(timer)
      canvas.setPointerCapture(event.pointerId)
    }, events)

    canvas.addEventListener('pointermove', (event) => {
      if (!pointers.has(event.pointerId)) return
      pointers.set(event.pointerId, [event.clientX, event.clientY])
      const { midpoint, distance } = geometry()
      if (!moved && Math.hypot(midpoint[0] - gesture.midpoint[0], midpoint[1] - gesture.midpoint[1]) <= 5) return
      moved = true
      canvas.classList.add('is-panning')
      zoom = boundedZoom(gesture.zoom + Math.log2(distance / gesture.distance))
      const [x, y] = localPoint(midpoint)
      center = offsetPoint(gesture.anchor, -x, -y, zoom)
      paint()
    }, events)

    function endGesture(event) {
      if (!pointers.delete(event.pointerId)) return
      if (pointers.size) {
        startGesture()
      } else {
        if (!moved && event.type === 'pointerup') mark(...localPoint([event.clientX, event.clientY]))
        canvas.classList.remove('is-panning')
        scheduleFrame()
      }
    }

    for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
      canvas.addEventListener(type, endGesture, events)
    }

    canvas.addEventListener('wheel', (event) => {
      if (!frame) return
      event.preventDefault()
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? MAP_HEIGHT : 1)
      zoomAt(Math.max(-0.7, Math.min(0.7, -delta / 240)), ...localPoint([event.clientX, event.clientY]))
    }, { ...events, passive: false })
    canvas.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter') return
      event.preventDefault()
      mark(0, 0)
    }, events)
    canvas.addEventListener('click', (event) => { if (!event.detail) mark(0, 0) }, events)

    const resizeMap = new ResizeObserver(() => { if (dialog.open) paint() })
    resizeMap.observe(canvas)
    map.current = { zoomAt, centerOn }
    paint()
    timer = window.setTimeout(loadFrame, 0)

    return () => {
      map.current = null
      listeners.abort()
      window.clearTimeout(timer)
      frameRequest += 1
      resizeMap.disconnect()
      pointers.clear()
      canvas.classList.remove('is-panning')
      frame?.image.remove()
    }
  }, [canvasRef, confirmRequest, coordinates, dialogRef, matchesRef, pinRef, setSelection, setStatus])

  return map
}
