import { describe, expect, it } from 'vitest';
import { annulWindowExpired, bannerWarnings } from '../lib/actaWarnings';

const REVERT =
  'ACTA_REVERT_FAILED: Gestión Académica no aceptó revertir el resultado de 2 alumno(s) (código 403). ' +
  'La inscripción en Gestión Académica sigue con el resultado del acta.';

describe('actaWarnings', () => {
  it('muestra ACTA_FUTURE_COURSE y ACTA_REVERT_FAILED sin el código, sin repetir ni otros avisos', () => {
    const out = bannerWarnings(
      ['ACTA_FUTURE_COURSE: El curso aún no comenzó.', 'PROFILE_MISSING:abc'],
      [REVERT, REVERT],
    );
    expect(out).toEqual([
      'El curso aún no comenzó.',
      'Gestión Académica no aceptó revertir el resultado de 2 alumno(s) (código 403). ' +
        'La inscripción en Gestión Académica sigue con el resultado del acta.',
    ]);
    expect(bannerWarnings(undefined, [])).toEqual([]);
  });

  it('deshabilita la anulación cuando venció annulableUntil (salvo acta ya anulada)', () => {
    const now = Date.parse('2026-12-09T12:00:00Z');
    expect(annulWindowExpired({ status: 'GENERADA', annulableUntil: '2026-12-09T11:59:00Z' }, now)).toBe(true);
    expect(annulWindowExpired({ status: 'GENERADA', annulableUntil: '2026-12-10T00:00:00Z' }, now)).toBe(false);
    expect(annulWindowExpired({ status: 'ANULADA', annulableUntil: '2026-12-01T00:00:00Z' }, now)).toBe(false);
    expect(annulWindowExpired({ status: 'GENERADA' }, now)).toBe(false);
  });
});
