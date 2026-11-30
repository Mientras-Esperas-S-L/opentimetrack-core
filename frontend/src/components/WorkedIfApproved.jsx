/** Cuánto tiempo de trabajo marcaría el día si se aprueba la corrección.
 *
 *  La tarjeta decía «Salida 17:58 → Salida 17:20» y la cuenta quedaba de
 *  cabeza. Lo que se firma al aprobar es la jornada que resulta, así que se
 *  enseña, con el mismo cálculo que el informe. Y si el día quedaría con una
 *  incidencia ---una entrada sin salida, por ejemplo--- se dice también, porque
 *  aprobar eso es aprobar un día que no cuadra.
 */

import Box from '@mui/material/Box'
import Typography from '@mui/material/Typography'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'

import { getCorrectionWorkedTime } from '../services/api.js'
import { dateOf, durationOf, hhmm } from './format.js'

function Diferencia({ antes, despues }) {
  const minutos = Math.round((despues - antes) / 60)
  if (!minutos) return null
  const signo = minutos > 0 ? '+' : '−'
  return (
    <Box component="span" sx={{ color: 'text.secondary' }}>
      {` (${signo}${durationOf(Math.abs(minutos))})`}
    </Box>
  )
}

export default function WorkedIfApproved({ correctionId }) {
  const { t } = useTranslation()
  const { data: dias } = useQuery({
    queryKey: ['corrections', correctionId, 'worked-time'],
    queryFn: () => getCorrectionWorkedTime(correctionId),
  })

  if (!dias?.length) return null

  return (
    <Box sx={{ mt: 1 }}>
      {dias.map((dia) => (
        <Typography key={dia.day} variant="body2" sx={{ fontVariantNumeric: 'tabular-nums' }}>
          {t('Tiempo de trabajo del {{dia}}:', { dia: dateOf(dia.day) })} {hhmm(dia.before_seconds)}{' '}
          → <strong>{hhmm(dia.after_seconds)}</strong>
          <Diferencia antes={dia.before_seconds} despues={dia.after_seconds} />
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
