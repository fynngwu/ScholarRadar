import { useEffect, useState } from 'react'

export interface Route {
  path: string
  params: URLSearchParams
}

function routeFromLocation(): Route {
  return { path: location.pathname.replace(/\/$/, '') || '/', params: new URLSearchParams(location.search) }
}

export function useRoute() {
  const [route, setRoute] = useState(routeFromLocation)
  useEffect(() => {
    const onPopState = () => setRoute(routeFromLocation())
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [])
  return route
}

export function go(path: string) {
  if (path === location.pathname + location.search) return
  history.pushState(null, '', path)
  window.dispatchEvent(new PopStateEvent('popstate'))
  window.scrollTo(0, 0)
}
