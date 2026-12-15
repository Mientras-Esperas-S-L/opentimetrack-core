/** Turnos que terminaron sin un fichaje: la cola de «Por decidir» y sus tres
 *  salidas.
 *
 *  Un turno de anteayer, sin fichajes, para una persona de identidad fija. Sale
 *  en «Sin fichar», y cada salida lo quita de la lista: la falta sin justificar
 *  lo pasa a «Anotadas» y se puede deshacer; el fichaje olvidado y la ausencia
 *  lo mandan a su propia cola, y mientras estén ahí el turno no sale.
 *
 *  Necesita la semilla de después de este cambio: la empresa de demostración
 *  busca turnos sin fichar desde una semana antes de sembrarse. Con una base
 *  sembrada antes, la fecha de inicio es la de la migración y anteayer no
 *  cuenta, que es justo lo que se pide para una empresa real.
 *
 *  Se monta y se desmonta todo dentro de la prueba: la base es compartida.
 */
import { expect, test } from '@playwright/test'

import { api, irA, vigilarConsola } from './apoyo.js'

const CORREO = 'sin.fichar.prueba@example.com'
const NOMBRE = 'Sinfichar Prueba'

const haceDias = (dias) => {
  const d = new Date()
  d.setDate(d.getDate() - dias)
  return d.toLocaleDateString('sv-SE', { timeZone: 'Europe/Madrid' })
}
const DIA = haceDias(2)

/** La persona de siempre, de alta y sin nada pendiente ese día. */
async function preparar(page) {
  const existentes = await api(page, `/employees/?search=${CORREO}&is_active=`)
  let quien = (existentes.body?.results ?? existentes.body ?? []).find(
    (p) => p.email === CORREO,
  )?.id
  if (!quien) {
    const alta = await api(page, '/employees/', {
      method: 'POST',
      body: { email: CORREO, first_name: 'Sinfichar', last_name: 'Prueba' },
    })
    expect(alta.status, JSON.stringify(alta.body)).toBe(201)
    quien = alta.body.id
  } else {
    await api(page, `/employees/${quien}/`, {
      method: 'PATCH',
      body: { is_active: true, contract_end: null, contract_start: null },
    })
  }
  await limpiar(page, quien)

  const turno = await api(page, '/shifts/', {
    method: 'POST',
    body: { employee: quien, day: DIA, segments: [{ start: '08:00', end: '16:00' }] },
  })
  expect(turno.status, JSON.stringify(turno.body)).toBe(201)
  return quien
}

/** Lo que una tanda anterior pudo dejar: el turno, la falta, la propuesta y la
 *  ausencia. */
async function limpiar(page, quien) {
  const faltas = await api(page, '/missed-shifts/')
  if ((faltas.body?.unjustified ?? []).some((f) => f.employee === quien && f.day === DIA)) {
    await api(page, '/missed-shifts/undo/', { method: 'POST', body: { employee: quien, day: DIA } })
  }
  await api(page, '/shifts/clear/', {
    method: 'POST',
    body: { employees: [quien], date_from: DIA, date_to: DIA },
  })
  const propuestas = await api(page, `/corrections/?employee=${quien}&status=AWAITING_EMPLOYEE`)
  for (const fila of propuestas.body?.results ?? []) {
    await api(page, `/corrections/${fila.id}/withdraw/`, {
      method: 'POST',
      body: { note: 'limpieza de la prueba' },
    })
  }
  const ausencias = await api(page, `/absences/?employee=${quien}&status=PENDING`)
  for (const fila of ausencias.body?.results ?? ausencias.body ?? []) {
    await api(page, `/absences/${fila.id}/cancel/`, { method: 'POST' })
  }
}

const tarjeta = (page) => page.getByTestId('turno-sin-fichar').filter({ hasText: NOMBRE })
const anotada = (page) => page.getByTestId('falta-sin-justificar').filter({ hasText: NOMBRE })

async function abrirLaCola(page) {
  await irA(page, '/panel/decisiones', 'Por decidir')
  await page.getByRole('tab', { name: /Sin fichar/ }).click()
}

test.describe('Turnos sin fichar', () => {
  test.use({ storageState: 'e2e/.sesiones/admin.json' })

  test('sale en la cola, se anota como falta y se deshace', async ({ page }) => {
    await irA(page, '/panel', 'Resumen')
    const quien = await preparar(page)
    // Después de preparar: las llamadas de montaje no son la pantalla.
    const ruido = vigilarConsola(page)
    try {
      await abrirLaCola(page)
      await expect(tarjeta(page)).toBeVisible()
      await expect(tarjeta(page)).toContainText('08:00–16:00')

      await tarjeta(page).getByRole('button', { name: 'Falta sin justificar' }).click()
      const dialogo = page.getByRole('dialog')
      await expect(dialogo.getByRole('button', { name: 'Anotar la falta' })).toBeDisabled()
      await dialogo.getByLabel('Nota').fill('No vino ni avisó (prueba).')
      await dialogo.getByRole('button', { name: 'Anotar la falta' }).click()

      await expect(tarjeta(page)).toHaveCount(0)
      await expect(anotada(page)).toContainText('No vino ni avisó (prueba).')

      await anotada(page).getByRole('button', { name: 'Deshacer' }).click()
      await expect(anotada(page)).toHaveCount(0)
      await expect(tarjeta(page)).toBeVisible()
      expect(ruido()).toEqual([])
    } finally {
      await limpiar(page, quien)
    }
  })

  test('el fichaje olvidado se propone con las horas del turno', async ({ page }) => {
    await irA(page, '/panel', 'Resumen')
    const quien = await preparar(page)
    try {
      await abrirLaCola(page)
      await tarjeta(page).getByRole('button', { name: 'Añadir el fichaje olvidado' }).click()

      const dialogo = page.getByRole('dialog')
      await expect(dialogo.getByLabel(/^Entrada/)).toHaveValue(`${DIA}T08:00`)
      await expect(dialogo.getByLabel(/^Salida/)).toHaveValue(`${DIA}T16:00`)
      await dialogo.getByLabel(/^Motivo/).fill('Trabajó el turno sin cobertura (prueba).')
      await dialogo.getByRole('button', { name: 'Proponer el fichaje' }).click()

      await expect(tarjeta(page)).toHaveCount(0)

      // Dos propuestas, entrada y salida, esperando a la persona (art. 4.b).
      const propuestas = await api(page, `/corrections/?employee=${quien}&status=AWAITING_EMPLOYEE`)
      const tipos = (propuestas.body?.results ?? []).map((fila) => fila.proposed_type).sort()
      expect(tipos).toEqual(['IN', 'OUT'])

      // Retiradas, el turno vuelve a la cola.
      await limpiar(page, quien)
      await api(page, '/shifts/', {
        method: 'POST',
        body: { employee: quien, day: DIA, segments: [{ start: '08:00', end: '16:00' }] },
      })
      await page.reload()
      await page.getByRole('tab', { name: /Sin fichar/ }).click()
      await expect(tarjeta(page)).toBeVisible()
    } finally {
      await limpiar(page, quien)
    }
  })

  test('la ausencia se registra con la persona y el día ya puestos', async ({ page }) => {
    await irA(page, '/panel', 'Resumen')
    const quien = await preparar(page)
    try {
      await abrirLaCola(page)
      await tarjeta(page).getByRole('button', { name: 'Registrar ausencia' }).click()

      const dialogo = page.getByRole('dialog')
      await expect(dialogo.getByRole('combobox', { name: /De quién/ })).toHaveValue(NOMBRE)
      await expect(dialogo.getByLabel('Desde *')).toHaveValue(DIA)

      await dialogo.getByRole('combobox', { name: /Qué pides/ }).click()
      await page
        .getByRole('option', { name: /asuntos propios|vacaciones/i })
        .first()
        .click()
      await expect(dialogo.getByLabel('Desde *')).toHaveValue(DIA)
      await dialogo.getByRole('button', { name: 'Registrar solicitud' }).click()

      await expect(dialogo).toBeHidden()
      await expect(tarjeta(page)).toHaveCount(0)
    } finally {
      await limpiar(page, quien)
    }
  })

  test('en el teléfono cabe, y una falta cuyo turno se borra avisa de que ya no cuadra', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await irA(page, '/panel', 'Resumen')
    const quien = await preparar(page)
    const ruido = vigilarConsola(page)
    try {
      await abrirLaCola(page)
      await expect(tarjeta(page)).toBeVisible()
      // Ni la tarjeta ni la barra de pestañas sacan la pantalla de su ancho, y los
      // tres botones quedan dentro.
      const sobra = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      )
      expect(sobra).toBeLessThanOrEqual(0)
      for (const nombre of [
        'Registrar ausencia',
        'Añadir el fichaje olvidado',
        'Falta sin justificar',
      ]) {
        const caja = await tarjeta(page).getByRole('button', { name: nombre }).boundingBox()
        expect(caja.x).toBeGreaterThanOrEqual(0)
        expect(caja.x + caja.width).toBeLessThanOrEqual(390)
      }

      await tarjeta(page).getByRole('button', { name: 'Falta sin justificar' }).click()
      await page.getByRole('dialog').getByLabel('Nota').fill('No vino (prueba).')
      await page.getByRole('dialog').getByRole('button', { name: 'Anotar la falta' }).click()
      await expect(anotada(page)).toBeVisible()
      await expect(anotada(page).getByTestId('falta-ya-no-cuadra')).toHaveCount(0)

      // Se borra el turno: la falta sigue escrita, pero ya no cuadra.
      await api(page, '/shifts/clear/', {
        method: 'POST',
        body: { employees: [quien], date_from: DIA, date_to: DIA },
      })
      await page.reload()
      await page.getByRole('tab', { name: /Sin fichar/ }).click()
      await expect(anotada(page).getByTestId('falta-ya-no-cuadra')).toBeVisible()
      expect(ruido()).toEqual([])
    } finally {
      await limpiar(page, quien)
    }
  })
})
