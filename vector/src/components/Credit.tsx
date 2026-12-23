/** In the header and not on the map: the picture comparison needs a map without text on it. */
export function Credit() {
  return (
    <span className="credit">
      <a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>
      {' · '}
      <a href="https://github.com/osmberlin/strassenraumkarte">Straßenraumkarte</a>
    </span>
  )
}
