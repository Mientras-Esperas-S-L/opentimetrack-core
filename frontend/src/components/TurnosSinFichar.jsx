import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Dialog from '@mui/material/Dialog'
import DialogActions from '@mui/material/DialogActions'
import DialogContent from '@mui/material/DialogContent'
import DialogTitle from '@mui/material/DialogTitle'
import Paper from '@mui/material/Paper'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'

import {
  markMissedShiftUnjustified,
  requestAbsence,
  requestCorrection,
  undoMissedShift,
} from '../services/api.js'
import { dateOf, durationOf, instantFromLocal, localInputOf } from './format.js'
import { Empty, ErrorNote, Loading } from './common.jsx'
import LeaveDialog from './LeaveDialog.jsx'

/** Las horas del turno, como se leen: «09:00–17:00», y los tramos de una
 *  jornada partida separados por coma. */
function horasDe(row) {
  return row.segments.map((tramo) => `${tramo.start}–${tramo.end}`).join(', ')
}

/** Añadir el fichaje olvidado: la entrada y la salida, con las horas del turno
 *  ya puestas.
 *
 *  No se apunta nada directamente. Son dos propuestas de corrección como las de
 *  «Fichajes» (art. 4.b): la persona las acepta o las discute, y quedan en el
 *  historial con el motivo, quién las propuso y cuándo. Las horas se pueden
 *  cambiar; lo que se escriba se lee en la hora de su centro. */
function FichajeOlvidadoDialog({ row, onClose, onDone }) {
  const { t } = useTranslation()
  const zona = row?.time_zone || undefined
  const [form, setForm] = useState(() => ({
    entrada: localInputOf(row?.starts_at, zona) ?? '',
    salida: localInputOf(row?.ends_at, zona) ?? '',
    motivo: '',
  }))
  const set = (campo) => (event) => setForm({ ...form, [campo]: event.target.value })

  const proponer = useMutation({
    // En serie: si la entrada no entra, no tiene sentido proponer la salida sola.
    mutationFn: async () => {
      for (const [tipo, hora] of [
        ['IN', form.entrada],
        ['OUT', form.salida],
      ]) {
        await requestCorrection({
          employee: row.employee,
          kind: 'ADD',
          proposed_type: tipo,
          proposed_timestamp: instantFromLocal(hora, zona),
          reason: form.motivo,
        })
      }
    },
    onSuccess: onDone,
  })

  return (
    <Dialog open={Boolean(row)} onClose={onClose} fullWidth maxWidth="sm">
      <form
        onSubmit={(event) => {
          event.preventDefault()
          proponer.mutate()
        }}
      >
        <DialogTitle>
          {t('Añadir el fichaje olvidado de {{quien}}', { quien: row?.employee_name })}
        </DialogTitle>
        <DialogContent>
          <ErrorNote error={proponer.error} />
          <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
            {t(
              'No se aplica todavía: se le propone a {{quien}} y cambia cuando lo acepte. Queda registrada con tu nombre, el momento y el motivo, y el fichaje original no se borra.',
              { quien: row?.employee_name },
            )}
          </Typography>
          <Stack sx={{ gap: 2, pt: 0.5 }}>
            <TextField
              required
              type="datetime-local"
              label={zona ? t('Entrada, en hora de {{zona}}', { zona }) : t('Entrada')}
              value={form.entrada}
              onChange={set('entrada')}
              slotProps={{ inputLabel: { shrink: true } }}
            />
            <TextField
              required
              type="datetime-local"
              label={zona ? t('Salida, en hora de {{zona}}', { zona }) : t('Salida')}
              value={form.salida}
              onChange={set('salida')}
              slotProps={{ inputLabel: { shrink: true } }}
            />
            <TextField
              required
              multiline
              minRows={3}
              label={t('Motivo')}
              placeholder={t('Por ejemplo: trabajó el turno pero el móvil se quedó sin batería.')}
              value={form.motivo}
              onChange={set('motivo')}
              helperText={t(
                'Obligatorio. Una corrección sin motivo no se distingue de una manipulación.',
              )}
            />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={onClose} disabled={proponer.isPending}>
            {t('Cancelar')}
          </Button>
          <Button
            type="submit"
            variant="contained"
            disabled={proponer.isPending || !form.entrada || !form.salida || !form.motivo.trim()}
          >
            {t('Proponer el fichaje')}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  )
}

/** Dejarlo como falta sin justificar. Pide una nota: es lo que se le cuenta a
 *  la persona, y lo que quedará escrito. */
function FaltaDialog({ row, onClose, onDone }) {
  const { t } = useTranslation()
  const [nota, setNota] = useState('')
  const anotar = useMutation({
    mutationFn: () =>
      markMissedShiftUnjustified({ employee: row.employee, day: row.day, note: nota }),
    onSuccess: onDone,
  })

  return (
    <Dialog open={Boolean(row)} onClose={onClose} fullWidth maxWidth="sm">
      <form
        onSubmit={(event) => {
          event.preventDefault()
          anotar.mutate()
        }}
      >
        <DialogTitle>{t('Falta sin justificar')}</DialogTitle>
        <DialogContent>
          <ErrorNote error={anotar.error} />
          <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
            {t(
              'El turno de {{quien}} del {{dia}} queda anotado como falta sin justificar. Se le avisa por correo y en la aplicación, con la nota que escribas. El registro de fichajes no cambia y se puede deshacer.',
              { quien: row?.employee_name, dia: dateOf(row?.day) },
            )}
          </Typography>
          <TextField
            required
            fullWidth
            multiline
            minRows={3}
            label={t('Nota')}
            placeholder={t('Por ejemplo: no vino ni avisó, y no ha traído justificante.')}
            value={nota}
            onChange={(event) => setNota(event.target.value)}
            slotProps={{ htmlInput: { maxLength: 200 } }}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={onClose} disabled={anotar.isPending}>
            {t('Cancelar')}
          </Button>
          <Button
            type="submit"
            variant="contained"
            color="error"
            disabled={anotar.isPending || !nota.trim()}
          >
            {t('Anotar la falta')}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  )
}

/** La cola de turnos que terminaron sin un solo fichaje.
 *
 *  Cada uno se resuelve de una de tres formas, y solo la última deja la
 *  decisión aquí: las otras dos van a su cola de siempre ---la ausencia, a
 *  aprobar; el fichaje, a que la persona lo acepte---, y mientras están ahí el
 *  turno no sale en esta lista. Si se rechazan, vuelve. */
export default function TurnosSinFichar({ rows, unjustified, loading, error }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [ausencia, setAusencia] = useState(null)
  const [fichaje, setFichaje] = useState(null)
  const [falta, setFalta] = useState(null)
  const [aviso, setAviso] = useState(null)

  const refrescar = () => {
    queryClient.invalidateQueries({ queryKey: ['missed-shifts'] })
    queryClient.invalidateQueries({ queryKey: ['absences'] })
    queryClient.invalidateQueries({ queryKey: ['corrections'] })
    queryClient.invalidateQueries({ queryKey: ['overview'] })
  }

  const registrar = useMutation({
    mutationFn: requestAbsence,
    onSuccess: () => {
      setAusencia(null)
      setAviso(t('Ausencia registrada. Queda en «Ausencias» hasta que se apruebe.'))
      refrescar()
    },
  })

  const deshacer = useMutation({
    mutationFn: (row) => undoMissedShift({ employee: row.employee, day: row.day }),
    onSuccess: () => {
      setAviso(t('Falta quitada. El turno vuelve a estar pendiente.'))
      refrescar()
    },
  })

  if (loading) return <Loading />

  return (
    <Stack sx={{ gap: 1.5 }}>
      <ErrorNote error={error ?? deshacer.error} />
      {aviso && (
        <Alert severity="success" variant="outlined" onClose={() => setAviso(null)}>
          {aviso}
        </Alert>
      )}

      {rows.length === 0 ? (
        <Empty>{t('No hay turnos sin fichar por resolver.')}</Empty>
      ) : (
        <>
          <Alert severity="info" variant="outlined">
            {t(
              'Turnos del cuadrante que terminaron sin ningún fichaje y sin ausencia que los cubra. No salen los festivos, los turnos de quien ya no estaba en la empresa ni lo que ya está en trámite.',
            )}
          </Alert>
          {rows.map((row) => (
            <Paper
              key={`${row.employee}-${row.day}`}
              variant="outlined"
              sx={{ p: 2 }}
              data-testid="turno-sin-fichar"
            >
              <Stack
                direction={{ xs: 'column', md: 'row' }}
                sx={{ gap: 2, justifyContent: 'space-between', alignItems: { md: 'center' } }}
              >
                <Box sx={{ minWidth: 0 }}>
                  <Typography sx={{ fontWeight: 600 }}>{row.employee_name}</Typography>
                  <Typography variant="body2" color="text.secondary">
                    {dateOf(row.day, { weekday: 'long' })} · {horasDe(row)} ·{' '}
                    {durationOf(row.expected_minutes)}
                    {row.crosses_midnight && ` · ${t('termina al día siguiente')}`}
                  </Typography>
                </Box>
                <Stack direction="row" sx={{ gap: 1, flexWrap: 'wrap' }}>
                  <Button
                    size="small"
                    variant="outlined"
                    onClick={() => {
                      registrar.reset()
                      setAusencia(row)
                    }}
                  >
                    {t('Registrar ausencia')}
                  </Button>
                  <Button size="small" variant="outlined" onClick={() => setFichaje(row)}>
                    {t('Añadir el fichaje olvidado')}
                  </Button>
                  <Button
                    size="small"
                    variant="outlined"
                    color="error"
                    onClick={() => setFalta(row)}
                  >
                    {t('Falta sin justificar')}
                  </Button>
                </Stack>
              </Stack>
            </Paper>
          ))}
        </>
      )}

      {unjustified.length > 0 && (
        <>
          <Typography variant="subtitle2" sx={{ mt: 2 }}>
            {t('Anotadas como falta sin justificar')}
          </Typography>
          {unjustified.map((row) => (
            <Paper
              key={`${row.employee}-${row.day}`}
              variant="outlined"
              sx={{ p: 2 }}
              data-testid="falta-sin-justificar"
            >
              <Stack
                direction={{ xs: 'column', md: 'row' }}
                sx={{ gap: 2, justifyContent: 'space-between', alignItems: { md: 'center' } }}
              >
                <Box sx={{ minWidth: 0 }}>
                  <Typography sx={{ fontWeight: 600 }}>{row.employee_name}</Typography>
                  <Typography variant="body2" color="text.secondary">
                    {dateOf(row.day, { weekday: 'long' })} ·{' '}
                    {t('anotada por {{quien}}', { quien: row.decided_by })}
                  </Typography>
                  <Typography variant="body2">{row.note}</Typography>
                  {row.still_missed === false && (
                    <Alert severity="warning" sx={{ mt: 1 }} data-testid="falta-ya-no-cuadra">
                      {t(
                        'Ese día ya tiene fichajes o una ausencia aprobada. Si la falta ya no es verdad, deshazla.',
                      )}
                    </Alert>
                  )}
                </Box>
                <Button
                  size="small"
                  color="inherit"
                  disabled={deshacer.isPending}
                  onClick={() => deshacer.mutate(row)}
                >
                  {t('Deshacer')}
                </Button>
              </Stack>
            </Paper>
          ))}
        </>
      )}

      <LeaveDialog
        forPerson
        open={Boolean(ausencia)}
        initial={
          ausencia
            ? { person: ausencia.employee, name: ausencia.employee_name, day: ausencia.day }
            : null
        }
        saving={registrar.isPending}
        error={registrar.error}
        onClose={() => setAusencia(null)}
        onSubmit={registrar.mutate}
      />

      {fichaje && (
        <FichajeOlvidadoDialog
          row={fichaje}
          onClose={() => setFichaje(null)}
          onDone={() => {
            setFichaje(null)
            setAviso(
              t('Fichaje propuesto. Queda pendiente de que {{quien}} lo acepte.', {
                quien: fichaje.employee_name,
              }),
            )
            refrescar()
          }}
        />
      )}

      {falta && (
        <FaltaDialog
          row={falta}
          onClose={() => setFalta(null)}
          onDone={() => {
            setFalta(null)
            refrescar()
          }}
        />
      )}
    </Stack>
  )
}
