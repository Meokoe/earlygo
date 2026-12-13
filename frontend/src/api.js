import axios from 'axios'

export const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL || (import.meta.env.DEV ? 'http://127.0.0.1:8000' : ''),
  timeout: 100_000,
})

export async function resolveMapPoint(coordinates, system, exact, signal) {
  const { data } = await api.post('/places/point', { coordinates, system, exact }, { signal })
  return { text: data.text, city: data.city, coordinates: data.coordinates, exact: data.exact }
}
