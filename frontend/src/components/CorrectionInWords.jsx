/** Qué pide una corrección y qué hace con el día, dicho en dos frases.
 *
 *  La tarjeta enseñaba «Entrada 10:46 del 30 nov → Entrada 08:00 del 30 nov» y
 *  debajo «Tiempo de trabajo del 30 nov: 06:03 → 08:49 (+2 h 47 min)», y quien
 *  tenía que aprobar no entendía qué se le pedía. Ahora lo dice como lo diría
 *  una persona: «Pide poner la entrada del 30 nov a las 08:00 en vez de a las
 *  10:46. El 30 nov pasaría de 6 h 3 min a 8 h 49 min trabajadas (+2 h 46 min).»
 *
 *  Tres cosas que antes engañaban:
 *
 *  - **La diferencia sale de los minutos que se ven**, no de los segundos: con
 *    una entrada a las 10:46:40, «10:46 → 08:00» decía +2 h 47 min.
 *  - **El día en curso se cuenta hasta ahora** (lo hace el servidor). Contado
 *    como el informe, un día sin salida es cero con «entrada sin salida», y para
 *    alguien que sigue trabajando eso no es una incidencia.
 *  - El día se escribe en el huso de la persona, como la hora.
 */

import Box from '@mui/material/Box'
import Typography from '@mui/material/Typography'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'

import { getCorrectionWorkedTime } from '../services/api.js'
import { dateOf, durationOf, timeOf } from './format.js'

const minutos = (segundos) => Math.floor((Number(segundos) || 0) / 60)

/** La frase de lo que se pide. Una por caso, para que cada idioma ponga su artículo. */
function loQuePide(t, correction, zone) {
  const { kind, target_detail: actual, proposed_timestamp: nueva, proposed_type: tipo } = correction
  const diaDe = (iso) => dateOf(iso, { timeZone: zone })
  const vieja = actual && timeOf(actual.timestamp, zone)
  const esEntrada = (actual?.punch_type ?? tipo) === 'IN'

  if (kind === 'VOID' && actual) {
    const dia = diaDe(actual.timestamp)
    return esEntrada
      ? t('Pide anular la entrada del {{dia}} a las {{vieja}}.', { dia, vieja })
      : t('Pide anular la salida del {{dia}} a las {{vieja}}.', { dia, vieja })
  }

  if (kind === 'ADD' && nueva) {
    const valores = { dia: diaDe(nueva), nueva: timeOf(nueva, zone) }
    return tipo === 'IN'
      ? t('Pide añadir una entrada el {{dia}} a las {{nueva}}.', valores)
      : t('Pide añadir una salida el {{dia}} a las {{nueva}}.', valores)
  }

  if (kind === 'MODIFY' && actual && nueva) {
    const dia = diaDe(actual.timestamp)
    // Si la hora nueva cae otro día, se dice cuál: «a las 00:10 del 01 dic».
    const otroDia = diaDe(nueva) !== dia
    const valores = {
      dia,
      vieja,
      nueva: otroDia
        ? t('{{hora}} del {{dia}}', { hora: timeOf(nueva, zone), dia: diaDe(nueva) })
        : timeOf(nueva, zone),
    }
    if (tipo && tipo !== actual.punch_type) {
      return esEntrada
        ? t(
            'Pide cambiar la entrada del {{dia}} a las {{vieja}} por una salida a las {{nueva}}.',
            valores,
          )
        : t(
            'Pide cambiar la salida del {{dia}} a las {{vieja}} por una entrada a las {{nueva}}.',
            valores,
          )
    }
    return esEntrada
      ? t('Pide poner la entrada del {{dia}} a las {{nueva}} en vez de a las {{vieja}}.', valores)
      : t('Pide poner la salida del {{dia}} a las {{nueva}} en vez de a las {{vieja}}.', valores)
  }

  return null
}

/** La frase de cómo queda el día. */
function comoQuedaElDia(t, dia) {
  const antes = minutos(dia.before_seconds)
  const despues = minutos(dia.after_seconds)
  const cambio = despues - antes
  const valores = {
    dia: dateOf(dia.day),
    antes: durationOf(antes),
    despues: durationOf(despues),
    diferencia: cambio
      ? `${cambio > 0 ? '+' : '−'}${durationOf(Math.abs(cambio))}`
      : t('sin cambio'),
  }

  if (dia.in_progress) {
    return t(
      'El {{dia}}, jornada en curso: lleva {{antes}} y con el cambio llevaría {{despues}} ({{diferencia}}).',
      valores,
    )
  }
  if (!cambio) return t('El {{dia}} se queda en {{antes}} trabajadas.', valores)
  return t('El {{dia}} pasaría de {{antes}} a {{despues}} trabajadas ({{diferencia}}).', valores)
}

export default function CorrectionInWords({ correction, zone }) {
  const { t } = useTranslation()
  const { data: dias } = useQuery({
    queryKey: ['corrections', correction.id, 'worked-time'],
    queryFn: () => getCorrectionWorkedTime(correction.id),
  })

  const pide = loQuePide(t, correction, zone)

  return (
    <Box sx={{ mt: 0.75 }}>
      {pide && <Typography variant="body2">{pide}</Typography>}
      {dias?.map((dia) => (
        <Typography key={dia.day} variant="body2" sx={{ mt: 0.5 }}>
          {comoQuedaElDia(t, dia)}
          {dia.after_incidents.length > 0 && (
            <Box component="span" sx={{ display: 'block', color: 'warning.main' }}>
              {t('Quedaría con incidencias: {{cuales}}', {
                cuales: dia.after_incidents.join(', '),
              })}
            </Box>
          )}
        </Typography>
      ))}
    </Box>
  )
}
