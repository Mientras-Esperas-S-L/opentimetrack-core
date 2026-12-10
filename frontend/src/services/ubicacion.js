/** Dónde se ficha, para quien empieza la jornada en la calle.
 *
 *  Solo se pide si la empresa lo tiene encendido (`punch_location`). Nunca
 *  frena el fichaje: sin permiso, sin señal o pasado el plazo, se ficha sin
 *  ubicación. El registro de jornada no puede depender del GPS.
 */

/** La posición del dispositivo como la quiere el servidor, o `null`. */
export function pedirUbicacion({ plazoMs = 8000 } = {}) {
  if (typeof navigator === 'undefined' || !navigator.geolocation) return Promise.resolve(null)
  return new Promise((resolve) => {
    // Por si el navegador no llega a contestar nunca (pasa con el permiso a medio pedir).
    const tope = setTimeout(() => resolve(null), plazoMs + 1000)
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        clearTimeout(tope)
        resolve({
          lat: pos.coords.latitude,
          lon: pos.coords.longitude,
          accuracy: pos.coords.accuracy ?? null,
        })
      },
      () => {
        clearTimeout(tope)
        resolve(null)
      },
      { enableHighAccuracy: true, timeout: plazoMs, maximumAge: 60000 },
    )
  })
}

/** El sitio en OpenStreetMap, para que el responsable lo vea en un mapa. */
export function enlaceAlMapa(ubicacion) {
  if (!ubicacion) return null
  const { lat, lon } = ubicacion
  return `https://www.openstreetmap.org/?mlat=${lat}&mlon=${lon}#map=18/${lat}/${lon}`
}
