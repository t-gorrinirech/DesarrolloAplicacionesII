// Avisos del acta que se muestran como banner (el texto llega del backend como "CODIGO: mensaje").
export const BANNER_CODES = ['ACTA_FUTURE_COURSE', 'ACTA_REVERT_FAILED'];

export function bannerWarnings(...lists) {
  const seen = new Set();
  const out = [];
  for (const w of lists.flat()) {
    if (typeof w !== 'string' || seen.has(w)) continue;
    const code = BANNER_CODES.find((c) => w.startsWith(c));
    if (!code) continue;
    seen.add(w);
    out.push(w.startsWith(`${code}: `) ? w.slice(code.length + 2) : w);
  }
  return out;
}

// Pasada la ventana de anulación (annulableUntil), el acta queda firme: solo Gestión Académica puede revertirla.
export function annulWindowExpired(acta, now = Date.now()) {
  if (!acta || acta.status === 'ANULADA' || !acta.annulableUntil) return false;
  return new Date(acta.annulableUntil).getTime() < now;
}
